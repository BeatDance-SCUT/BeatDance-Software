const encoder = new TextEncoder();
const digestKey = /^[0-9a-f]{64}$/;
const chunkLimit = 1024 * 1024;
const entryLimit = 1_000_000;
const ttl = 30 * 24 * 60 * 60 * 1000;
const json = (value, status = 200) => Response.json(value, {status, headers: {"cache-control": "no-store"}});
const fail = (message, status) => json({error: message}, status);
const hex = buffer => Array.from(new Uint8Array(buffer), x => x.toString(16).padStart(2, "0")).join("");
const random = () => hex(crypto.getRandomValues(new Uint8Array(32)));
const hash = async bytes => hex(await crypto.subtle.digest("SHA-256", bytes));
const hashText = text => hash(encoder.encode(text));

async function passwordHash(password, salt, pepper) {
  const key = await crypto.subtle.importKey("raw", encoder.encode(`${password}\0${pepper}`), "PBKDF2", false, ["deriveBits"]);
  return hex(await crypto.subtle.deriveBits({name: "PBKDF2", hash: "SHA-256", salt: encoder.encode(salt), iterations: 100000}, key, 256));
}

function equal(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

async function readBody(request, limit) {
  const reader = request.body?.getReader();
  if (!reader) return new Uint8Array();
  const parts = [];
  let size = 0;
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel();
      throw new RangeError("请求过大。");
    }
    parts.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const part of parts) {
    body.set(part, offset);
    offset += part.length;
  }
  return body;
}

async function accountAction(request, env, action) {
  if (!env.AUTH_PEPPER) return fail("身份验证服务尚未配置。", 503);
  const ip = request.headers.get("CF-Connecting-IP") ?? "local";
  if (!(await env.AUTH_LIMIT.limit({key: ip})).success) return fail("请一分钟后重试。", 429);
  const input = JSON.parse(new TextDecoder().decode(await readBody(request, 4096)));
  const login = typeof input?.login === "string" ? input.login.trim().toLowerCase() : "";
  const {password} = input ?? {};
  if (!/^[a-z0-9][a-z0-9_.-]{2,31}$/.test(login) || typeof password !== "string" || password.length < 8 || password.length > 128) {
    return fail("请输入有效的登录名及至少 8 字符的密码。", 400);
  }
  let account = await env.DB.prepare("SELECT * FROM accounts WHERE login=?").bind(login).first();
  let recovery;
  if (action === "register") {
    if (account) return fail("该登录名已被使用。", 409);
    account = {id: crypto.randomUUID(), salt: random()};
    recovery = random();
    const result = await env.DB.prepare("INSERT OR IGNORE INTO accounts VALUES (?,?,?,?,?)")
      .bind(account.id, login, account.salt, await passwordHash(password, account.salt, env.AUTH_PEPPER), await hashText(recovery)).run();
    if (!result.meta.changes) return fail("该登录名已被使用。", 409);
  } else if (action === "recover") {
    const supplied = typeof input.code === "string" ? input.code.trim() : "";
    if (!account || !digestKey.test(supplied) || !equal(await hashText(supplied), account.recovery)) return fail("恢复码无效。", 401);
    recovery = random();
    const salt = random();
    const result = await env.DB.batch([
      env.DB.prepare("UPDATE accounts SET salt=?,password=?,recovery=? WHERE id=? AND recovery=?")
        .bind(salt, await passwordHash(password, salt, env.AUTH_PEPPER), await hashText(recovery), account.id, account.recovery),
      env.DB.prepare("DELETE FROM sessions WHERE account=? AND EXISTS (SELECT 1 FROM accounts WHERE id=? AND salt=?)")
        .bind(account.id, account.id, salt),
    ]);
    if (!result[0].meta.changes) return fail("恢复码已使用。", 409);
  } else {
    const expected = await passwordHash(password, account?.salt ?? env.AUTH_PEPPER, env.AUTH_PEPPER);
    if (!equal(expected, account?.password ?? "0".repeat(64)) || !account) return fail("登录名或密码无效。", 401);
  }
  const token = random();
  await env.DB.prepare("INSERT INTO sessions VALUES (?,?,?)").bind(await hashText(token), account.id, Date.now() + ttl).run();
  return json({id: account.id, login, token, recovery});
}

async function changes(request, url, env, account) {
  if (request.method === "GET") {
    const cursor = Number(url.searchParams.get("after") ?? 0);
    if (!Number.isSafeInteger(cursor) || cursor < 0) return fail("同步游标无效。", 400);
    const {results} = await env.DB.prepare("SELECT seq,operation,body FROM changes WHERE account=? AND seq>? ORDER BY seq LIMIT 8")
      .bind(account, cursor).all();
    return json({changes: results.map(row => ({...row, body: JSON.parse(row.body)}))});
  }
  if (request.method !== "POST") return fail("不支持该操作。", 405);
  const raw = await readBody(request, entryLimit);
  const body = JSON.parse(new TextDecoder().decode(raw));
  if (!body || !["training", "work", "profile", "preferences", "imports"].includes(body.kind)
      || typeof body.id !== "string" || body.id.length > 128 || !Array.isArray(body.files) || body.files.length > 64
      || (body.operation != null && (typeof body.operation !== "string" || !/^[0-9a-f]{32}$/.test(body.operation)))
      || !Array.isArray(body.payload) || body.payload.length < 1 || body.payload.length > 100
      || body.payload.some(key => typeof key !== "string" || !digestKey.test(key))) {
    return fail("同步记录无效。", 400);
  }
  for (const file of body.files) {
    if (typeof file?.name !== "string" || file.name.length > 240 || !Array.isArray(file.chunks)
        || file.chunks.length > 350 || file.chunks.some(key => typeof key !== "string" || !digestKey.test(key))) {
      return fail("文件清单无效。", 400);
    }
  }
  const operation = body.operation ?? await hash(raw);
  const bodyText = new TextDecoder().decode(raw);
  await env.DB.prepare("INSERT OR IGNORE INTO changes(account,operation,body) VALUES (?,?,?)")
    .bind(account, operation, bodyText).run();
  const row = await env.DB.prepare("SELECT seq,body FROM changes WHERE account=? AND operation=?").bind(account, operation).first();
  if (row.body !== bodyText) return fail("同步操作标识冲突。", 409);
  return json({seq: row.seq, operation});
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      if (request.method === "GET" && url.pathname === "/health") return json({service: "beatdance-sync", version: 1});
      const action = /^\/v1\/auth\/(login|register|recover)$/.exec(url.pathname);
      if (action && request.method === "POST") return await accountAction(request, env, action[1]);
      const token = /^Bearer ([0-9a-f]{64})$/.exec(request.headers.get("Authorization") ?? "");
      if (!token) return fail("请登录云端账号。", 401);
      const tokenHash = await hashText(token[1]);
      const session = await env.DB.prepare("SELECT account FROM sessions WHERE token=? AND expires>?").bind(tokenHash, Date.now()).first();
      if (!session) return fail("登录已过期，请重新登录。", 401);
      if (url.pathname === "/v1/auth/logout" && request.method === "POST") {
        await env.DB.prepare("DELETE FROM sessions WHERE token=?").bind(tokenHash).run();
        return json({ok: true});
      }
      if (url.pathname === "/v1/changes") return await changes(request, url, env, session.account);
      const key = /^\/v1\/blobs\/([0-9a-f]{64})$/.exec(url.pathname)?.[1];
      if (key) {
        const path = `${session.account}/${key}`;
        if (request.method === "PUT") {
          const payload = await readBody(request, chunkLimit);
          if (await hash(payload) !== key) return fail("文件校验失败。", 422);
          await env.BLOBS.put(path, payload);
          return json({ok: true});
        }
        if (request.method === "HEAD") return new Response(null, {status: await env.BLOBS.head(path) ? 200 : 404});
        if (request.method === "GET") {
          const object = await env.BLOBS.get(path);
          if (object) return new Response(object.body, {headers: {"content-type": "application/octet-stream", "cache-control": "no-store"}});
        }
      }
      return fail("找不到该资源。", 404);
    } catch (error) {
      if (error instanceof RangeError) return fail(error.message, 413);
      if (error instanceof SyntaxError) return fail("JSON 格式无效。", 400);
      console.error(error.name);
      return fail("同步暂不可用，请重试。", 503);
    }
  },
};
