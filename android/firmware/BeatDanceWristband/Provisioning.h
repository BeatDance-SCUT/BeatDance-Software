#pragma once

#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>

namespace provisioning {
constexpr int button = 0;
constexpr unsigned slots = 4;
constexpr unsigned long wifiRetry = 11000;
constexpr unsigned long apDuration = 180000;
constexpr char apPassword[] = "test1234";
Preferences store;
WebServer web(80);
String apName;
bool active = false;
unsigned nextSlot = 0;
unsigned long expiresAt = 0;
unsigned long attemptAt = 0;
unsigned long pressedAt = 0;

String field(char prefix, unsigned slot) {
  return String(prefix) + String(slot);
}

void provision() {
  if (!active || web.client().localIP() != WiFi.softAPIP() || !web.hasArg("ssid") || !web.hasArg("password")) {
    web.send(403, "text/plain", "Provisioning access point required");
    return;
  }
  const String ssid = web.arg("ssid");
  const String password = web.arg("password");
  if (!ssid.length() || ssid.length() > 32 || (password.length() && (password.length() < 8 || password.length() > 63))) {
    web.send(400, "text/plain", "Invalid Wi-Fi profile");
    return;
  }
  unsigned slot = store.getUChar("write", 0) % slots;
  for (unsigned i = 0; i < slots; ++i) {
    if (store.getString(field('s', i).c_str()) == ssid) {
      slot = i;
      break;
    }
  }
  if (!store.putString(field('s', slot).c_str(), ssid)) {
    web.send(500, "text/plain", "Cannot save profile");
    return;
  }
  store.putString(field('p', slot).c_str(), password);
  store.putUChar("write", (slot + 1) % slots);
  nextSlot = slot;
  expiresAt = millis() + 1600;
  attemptAt = expiresAt;
  web.send(200, "text/plain", "Saved");
  WiFi.disconnect(false, false);
}

void open() {
  if (active) return;
  WiFi.mode(WIFI_AP_STA);
  if (!WiFi.softAP(apName.c_str(), apPassword)) {
    WiFi.mode(WIFI_STA);
    return;
  }
  web.begin();
  active = true;
  expiresAt = millis() + apDuration;
  Serial.printf("Pairing hotspot %s / %s\n", apName.c_str(), apPassword);
}
}

void provisioningBegin() {
  using namespace provisioning;
  pinMode(button, INPUT_PULLUP);
  WiFi.mode(WIFI_STA);
  WiFi.persistent(false);
  WiFi.setAutoReconnect(false);
  WiFi.setSleep(false);
  store.begin("beatdance-net", false);
  char suffix[7];
  snprintf(suffix, sizeof(suffix), "%06lx", (unsigned long)(ESP.getEfuseMac() & 0xffffff));
  apName = String("BeatDance-") + suffix;
  bool configured = false;
  for (unsigned i = 0; i < slots; ++i) configured |= store.getString(field('s', i).c_str()).length() > 0;
  web.on("/provision", HTTP_POST, provision);
  if (!configured) open();
}

void provisioningTick(unsigned long now) {
  using namespace provisioning;
  if (digitalRead(button) == LOW) {
    if (!pressedAt) pressedAt = now;
    if (now - pressedAt >= 1500) open();
  } else {
    pressedAt = 0;
  }
  if (active) {
    web.handleClient();
    if ((long)(now - expiresAt) < 0) return;
    web.stop();
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
    active = false;
  }
  if (WiFi.status() == WL_CONNECTED || (long)(now - attemptAt) < 0) return;
  attemptAt = now + wifiRetry;
  for (unsigned i = 0; i < slots; ++i) {
    const unsigned slot = nextSlot;
    nextSlot = (nextSlot + 1) % slots;
    const String ssid = store.getString(field('s', slot).c_str());
    if (!ssid.length()) continue;
    const String password = store.getString(field('p', slot).c_str());
    WiFi.begin(ssid.c_str(), password.c_str());
    break;
  }
}
