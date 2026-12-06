// Run with: npm test (node --test, no extra packages)
import assert from "node:assert/strict";
import { test } from "node:test";
import { adjacent, canStep, CELLS, formatTime, generate, isSolved, publicPuzzle, shareText } from "./mishwar.ts";

const slugs = Array.from({ length: 200 }, (_, i) => `2026-${String((i % 12) + 1).padStart(2, "0")}-${String((i % 28) + 1).padStart(2, "0")}-${i}`);

test("every generated grid is solvable by its own solution", () => {
  for (const slug of slugs) {
    const g = generate("cars", slug);
    assert.equal(g.solution.length, CELLS);
    assert.equal(new Set(g.solution).size, CELLS, "each square once");
    for (let i = 1; i < CELLS; i++) assert.ok(adjacent(g.solution[i - 1]!, g.solution[i]!), "side-by-side steps");
    assert.equal(g.checkpoints.length, 6);
    assert.ok(!g.checkpoints.includes(g.start) && !g.checkpoints.includes(g.end));
    const order = g.checkpoints.map((c) => g.solution.indexOf(c));
    assert.deepEqual([...order].sort((a, b) => a - b), order, "checkpoints in route order");
    assert.ok(isSolved(publicPuzzle(g), g.solution));
  }
});

test("same sector and slug give the same grid; another sector gives another", () => {
  assert.deepEqual(generate("cars", "2026-12-06"), generate("cars", "2026-12-06"));
  assert.notDeepEqual(generate("cars", "2026-12-06"), generate("finance", "2026-12-06"));
});

test("rules refuse skipped checkpoints, repeats, jumps and an early finish", () => {
  const g = generate("cars", "2026-12-06");
  const p = publicPuzzle(g);
  const firstCp = g.solution.indexOf(g.checkpoints[0]!);
  // Every step of the solution is allowed.
  for (let i = 1; i < CELLS; i++) assert.ok(canStep(p, g.solution.slice(0, i), g.solution[i]!));
  // Not a square already on the route, nor one that is not next to the last.
  assert.ok(!canStep(p, g.solution.slice(0, 3), g.solution[1]!));
  const far = g.solution.find((c) => !adjacent(c, g.start) && c !== g.start)!;
  assert.ok(!canStep(p, [g.start], far));
  // Checkpoint 2 before checkpoint 1 is refused.
  const cp2 = g.checkpoints[1]!;
  const before = g.solution.slice(0, firstCp);
  if (before.length && adjacent(before[before.length - 1]!, cp2)) assert.ok(!canStep(p, before, cp2));
  // The flag only when every other square is filled.
  assert.ok(!isSolved(p, g.solution.slice(0, CELLS - 1)));
});

test("time and share text", () => {
  assert.equal(formatTime(102), "1:42");
  assert.equal(formatTime(5), "0:05");
  assert.equal(shareText("Mishwar", 3, 102), "Mishwar #3 ⏱ 1:42");
});
