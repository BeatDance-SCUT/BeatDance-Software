CREATE TABLE accounts (
  id TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE, salt TEXT NOT NULL, password TEXT NOT NULL,
  recovery TEXT NOT NULL
);
CREATE TABLE sessions (token TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id), expires INTEGER NOT NULL);
CREATE INDEX sessions_by_account ON sessions(account);
CREATE TABLE changes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  account TEXT NOT NULL REFERENCES accounts(id),
  operation TEXT NOT NULL,
  body TEXT NOT NULL,
  UNIQUE(account, operation)
);
CREATE INDEX changes_by_account ON changes(account, seq);
