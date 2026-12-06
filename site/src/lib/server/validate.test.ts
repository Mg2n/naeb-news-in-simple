import assert from "node:assert/strict";
import { test } from "node:test";
import { isToken, newToken, normalizeEmail, pageLang, parseLang, safeEqual } from "./validate.ts";

test("emails are trimmed, lower-cased and checked", () => {
  assert.equal(normalizeEmail("  Test.Reader@Example.COM "), "test.reader@example.com");
  for (const bad of ["", "nope", "a@b", "a b@c.com", "<a@b.com>", 42, null, `${"a".repeat(250)}@b.com`]) {
    assert.equal(normalizeEmail(bad), null, String(bad));
  }
});

test("lang and page lang", () => {
  assert.equal(parseLang("both"), "both");
  assert.equal(parseLang("fr"), null);
  assert.equal(pageLang("both"), "ar");
  assert.equal(pageLang("en"), "en");
});

test("tokens are 64 hex chars and unique", () => {
  const a = newToken();
  assert.ok(isToken(a) && a !== newToken());
  assert.ok(!isToken("x".repeat(64)) && !isToken(undefined));
});

test("safeEqual", () => {
  assert.ok(safeEqual("secret", "secret"));
  assert.ok(!safeEqual("secret", "secreT") && !safeEqual("secret", "secret2") && !safeEqual("", "x"));
});
