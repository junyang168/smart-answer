import test from "node:test";
import assert from "node:assert/strict";
import { reviewActor } from "../src/app/utils/review-actor.ts";

test("direct anonymous development entry uses the same configured actor as the API", () => {
  assert.equal(reviewActor(undefined, "development", undefined), "dev@localhost");
  assert.equal(reviewActor(null, "development", "preview@example.com"), "preview@example.com");
});
test("signed-in identity is preserved, including accounts without editor permission", () => {
  for (const environment of ["development", "production", "test"]) {
    assert.equal(reviewActor("reader@example.com", environment, "dev@localhost"), "reader@example.com");
  }
});
test("anonymous production and test requests never acquire a development identity", () => {
  for (const environment of ["production", "test", undefined]) {
    assert.equal(reviewActor(undefined, environment, "dev@localhost"), undefined);
  }
});
