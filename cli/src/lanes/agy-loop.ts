/** `agy-loop [args...]` — the edit-only agy loop. Every argument belongs to caddis_agy_loop.py. */
import { agyLoopMain } from './agyLoop.js';

process.exitCode = agyLoopMain(process.argv.slice(2));
