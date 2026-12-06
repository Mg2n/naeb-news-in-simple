// Mishwar: a weekly route puzzle on a 6x6 grid.
//
// The player draws one continuous route from the car to the flag, moving between side-by-side
// squares, passing the numbered checkpoints in order and filling every square exactly once.
//
// Generation is seeded by "<sector>:<slug>", so every reader gets the same grid each week and
// a rebuild never changes a published puzzle. We build a full solution route first (a random
// Hamiltonian path), then place the car at its start, the flag at its end and the checkpoints
// along it, so every grid is solvable by construction.
//
// No imports: the page script and node --test both load this file directly.

export const SIZE = 6;
export const CELLS = SIZE * SIZE;
const CHECKPOINTS = 6;

/** A square, numbered row by row from the top-left: row * SIZE + col. */
export type Cell = number;

export interface Puzzle {
  size: number;
  start: Cell;
  end: Cell;
  /** Checkpoint 1, 2, ... in the order the route must reach them. */
  checkpoints: Cell[];
}

export interface Generated extends Puzzle {
  /** One valid route (others may exist). Not sent to the page. */
  solution: Cell[];
}

// ---------- seeded randomness ----------

/** FNV-1a: a string to a 32-bit seed. */
export function hashSeed(text: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/** mulberry32: a small, fast PRNG returning [0, 1). */
export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ---------- grid ----------

export function neighbours(cell: Cell, size = SIZE): Cell[] {
  const r = Math.floor(cell / size);
  const c = cell % size;
  const out: Cell[] = [];
  if (r > 0) out.push(cell - size);
  if (r < size - 1) out.push(cell + size);
  if (c > 0) out.push(cell - 1);
  if (c < size - 1) out.push(cell + 1);
  return out;
}

export function adjacent(a: Cell, b: Cell, size = SIZE): boolean {
  return neighbours(a, size).includes(b);
}

// ---------- generation ----------

/**
 * A random route through every square. Depth-first search that tries the neighbour with the
 * fewest free onward squares first (Warnsdorff's rule, ties broken at random), with
 * backtracking, so it always finishes quickly on a 6x6 grid.
 */
function hamiltonianPath(random: () => number, size: number): Cell[] {
  const total = size * size;
  for (let attempt = 0; attempt < 50; attempt++) {
    const start = Math.floor(random() * total);
    const seen = new Uint8Array(total);
    const path: Cell[] = [start];
    seen[start] = 1;
    let budget = 20000;
    const free = (cell: Cell) => neighbours(cell, size).filter((n) => !seen[n]).length;
    const walk = (): boolean => {
      if (path.length === total) return true;
      if (--budget < 0) return false;
      const here = path[path.length - 1]!;
      const options = neighbours(here, size)
        .filter((n) => !seen[n])
        .map((n) => ({ n, score: free(n) + random() * 0.9 }))
        .sort((a, b) => a.score - b.score);
      for (const { n } of options) {
        seen[n] = 1;
        path.push(n);
        if (walk()) return true;
        path.pop();
        seen[n] = 0;
      }
      return false;
    };
    if (walk()) return path;
  }
  throw new Error("Mishwar: could not build a route");
}

/** Positions along the route for checkpoints 1..count, spread out with a little jitter. */
function checkpointIndices(random: () => number, length: number, count: number): number[] {
  const step = (length - 1) / (count + 1);
  const out: number[] = [];
  for (let i = 1; i <= count; i++) {
    const jitter = Math.round((random() - 0.5) * (step - 1));
    const min = (out[out.length - 1] ?? 0) + 1;
    const max = length - 2 - (count - i);
    out.push(Math.min(max, Math.max(min, Math.round(i * step) + jitter)));
  }
  return out;
}

export function generate(sector: string, slug: string, size = SIZE): Generated {
  const random = rng(hashSeed(`${sector}:${slug}`));
  const solution = hamiltonianPath(random, size);
  const checkpoints = checkpointIndices(random, solution.length, CHECKPOINTS).map((i) => solution[i]!);
  return { size, start: solution[0]!, end: solution[solution.length - 1]!, checkpoints, solution };
}

/** The puzzle without its solution, for the page. */
export function publicPuzzle(g: Generated): Puzzle {
  return { size: g.size, start: g.start, end: g.end, checkpoints: g.checkpoints };
}

// ---------- rules (used by the page while playing) ----------

/** How many checkpoints the route has passed, in order. */
export function checkpointsReached(puzzle: Puzzle, path: Cell[]): number {
  let next = 0;
  for (const cell of path) if (cell === puzzle.checkpoints[next]) next++;
  return next;
}

/** Whether the route may go on to `cell`. */
export function canStep(puzzle: Puzzle, path: Cell[], cell: Cell): boolean {
  const last = path[path.length - 1];
  if (last === undefined || path.includes(cell) || !adjacent(last, cell, puzzle.size)) return false;
  const cp = puzzle.checkpoints.indexOf(cell);
  if (cp !== -1 && cp !== checkpointsReached(puzzle, path)) return false;
  if (cell === puzzle.end) {
    return path.length === puzzle.size * puzzle.size - 1 && checkpointsReached(puzzle, path) === puzzle.checkpoints.length;
  }
  return true;
}

/** A finished route: starts at the car, legal steps, every square once, ends at the flag. */
export function isSolved(puzzle: Puzzle, path: Cell[]): boolean {
  if (path.length !== puzzle.size * puzzle.size || path[0] !== puzzle.start) return false;
  for (let i = 1; i < path.length; i++) {
    if (!canStep(puzzle, path.slice(0, i), path[i]!)) return false;
  }
  return path[path.length - 1] === puzzle.end;
}

/** 102 seconds -> "1:42". */
export function formatTime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function shareText(name: string, number: number, seconds: number): string {
  return `${name} #${number} ⏱ ${formatTime(seconds)}`;
}
