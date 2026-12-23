// Time limits for tests that run the real key derivation.
//
// crypto.js derives the session key with 600,000 PBKDF2 rounds, and these tests
// run it unshortened. That is pure CPU work: about 0.15 s on an idle developer
// machine, up to 3 s on a busy one. The defaults of Vitest (1 s per vi.waitFor,
// 5 s per test) then fail a page that behaves correctly. A limit only says when
// to give up: a condition that is met ends the wait at once, so the generous
// values cost nothing in a passing run.
import { vi } from "vitest";

// For a vi.waitFor whose condition needs a derivation to finish. Shorter than
// the test limit, so that a failure names the unmet condition.
export const DERIVATION_WAIT = { timeout: 15_000 };

const TEST_LIMIT = 40_000;

// For files whose tests derive more than once. Call it before the first test
// is declared; it applies to every test and hook of that file.
export function allowSlowKeyDerivation() {
    vi.setConfig({ testTimeout: TEST_LIMIT, hookTimeout: TEST_LIMIT });
}
