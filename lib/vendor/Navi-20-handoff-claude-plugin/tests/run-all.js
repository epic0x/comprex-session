// Runs every tests/*.test.js file and exits non-zero if any fail. No dependencies.
// Run: node tests/run-all.js   (HK_SCRIPTS=<dir> tests another copy of scripts/)
const { spawnSync } = require('child_process');
const fs = require('fs'), path = require('path');

const files = fs.readdirSync(__dirname).filter(f => f.endsWith('.test.js')).sort();
let failed = 0;
for (const f of files) {
  const r = spawnSync(process.execPath, [path.join(__dirname, f)], { encoding: 'utf8', env: process.env });
  const lines = (r.stdout || '').trim().split(/\r?\n/);
  for (const l of lines) if (l.startsWith('FAIL ')) console.log(`${f}: ${l}`);
  console.log(lines[lines.length - 1] || `${f}: no output`);
  if (r.status !== 0) { failed++; if (r.stderr) console.log(r.stderr.trim()); }
}
console.log(failed ? `\n${failed} of ${files.length} test files FAILED` : `\nAll ${files.length} test files passed`);
process.exit(failed ? 1 : 0);
