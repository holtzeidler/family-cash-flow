// The CI conflict-marker check: catches real conflicts, ignores separators and fixtures, and the repo is clean.
const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { spawnSync } = require("child_process");

const root = path.join(__dirname, "..");
const script = path.join(root, "scripts", "check-merge-conflict-markers.sh");
// Built from pieces so this file never contains a marker at the start of a line.
const START = "<".repeat(7);
const MID = "=".repeat(7);
const END = ">".repeat(7);
const BASE = "|".repeat(7);

const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bw-conflict-"));
let n = 0;
function check(content, name) {
  const file = path.join(dir, `${n++}-${name || "file.css"}`);
  fs.writeFileSync(file, content);
  const r = spawnSync("bash", [script, file], { encoding: "utf8" });
  return { code: r.status, out: `${r.stdout}${r.stderr}` };
}

// 1. A real conflict is caught, with file and line.
{
  const r = check(`.a{color:red}\n${START} ours\n.b{}\n${MID}\n.c{}\n${END} theirs\n`);
  assert.strictEqual(r.code, 1);
  assert.ok(/line=2::Unresolved merge conflict start marker/.test(r.out), r.out);
  assert.ok(/line=4::Unresolved merge conflict divider/.test(r.out), r.out);
  assert.ok(/line=6::Unresolved merge conflict end marker/.test(r.out), r.out);
}

// 2. The shape of the staging stylesheet conflict (a closing brace sat inside the block), CRLF too, and diff3.
{
  const css = `#x{a:b}\n${START} ours\n}\n${MID}\n${END} theirs\n.next{}\n`;
  assert.strictEqual(check(css, "styles.css").code, 1);
  assert.strictEqual(check(css.replace(/\n/g, "\r\n"), "crlf.css").code, 1);
  const diff3 = `${START} HEAD\na\n${BASE} base\nb\n${MID}\nc\n${END} branch\n`;
  const r = check(diff3, "x.js");
  assert.strictEqual(r.code, 1);
  assert.ok(/common-ancestor marker/.test(r.out));
  assert.strictEqual(check(`${START}\nx\n${END}\n`, "bare.html").code, 1, "markers without labels");
}

// 3. No false positives for separators, banners, indentation, longer runs and mid-line text.
{
  const ok = [
    `/* ${MID} */\n.a{}\n/* ${MID}${MID} */\n`,
    `# ${MID}\n# Section\n# ${MID}\nx = 1\n`,
    `${MID}\n`, // a lone divider with no start marker is not a conflict
    `  ${START} indented\n  ${MID}\n  ${END}\n`,
    `const s = "${START} not at line start";\nconst t = '${END}';\n`,
    `${"<".repeat(8)} eight\n${">".repeat(8)} eight\n`,
    `<!-- ${MID} -->\n<p>a ${START} b</p>\n`,
    `${BASE} not in a block\n`,
    "",
  ];
  ok.forEach((c, i) => {
    const r = check(c, `ok${i}.js`);
    assert.strictEqual(r.code, 0, `clean case ${i}: ${r.out}`);
  });
  // One file's open block does not leak into the next file.
  const a = path.join(dir, "leak-a.js");
  const b = path.join(dir, "leak-b.js");
  fs.writeFileSync(a, `${START} x\n`);
  fs.writeFileSync(b, `${MID}\n`);
  const r = spawnSync("bash", [script, b], { encoding: "utf8" });
  assert.strictEqual(r.status, 0);
}

// 4. It would have caught the real staging stylesheet conflict (skipped where that commit is not in the checkout).
{
  const bad = spawnSync("git", ["cat-file", "-e", "e879320f^{commit}"], { cwd: root });
  if (bad.status === 0) {
    const css = spawnSync("git", ["show", "e879320f:frontend/styles.css"], { cwd: root, encoding: "utf8", maxBuffer: 1 << 28 });
    const r = check(css.stdout, "staging-styles.css");
    assert.strictEqual(r.code, 1, "the recent staging stylesheet conflict is detected");
    const fixed = spawnSync("git", ["show", "e4df8405:frontend/styles.css"], { cwd: root, encoding: "utf8", maxBuffer: 1 << 28 });
    if (fixed.status === 0) assert.strictEqual(check(fixed.stdout, "fixed-styles.css").code, 0, "and the resolved stylesheet passes");
  } else {
    console.log("(historical staging conflict commit not available here; skipped)");
  }
}

// 5. Every tracked source file in this checkout is clean (this is what CI runs).
{
  const r = spawnSync("bash", [script], { cwd: root, encoding: "utf8" });
  assert.strictEqual(r.status, 0, r.stdout + r.stderr);
  assert.ok(/No merge conflict markers in \d+ source files/.test(r.stdout), r.stdout);
}

// 6. Wiring: both deploy workflows run it first, and it needs nothing installed.
{
  const read = (f) => fs.readFileSync(path.join(root, ".github", "workflows", f), "utf8");
  const reusable = read("merge-conflict-markers.yml");
  assert.ok(/workflow_call:/.test(reusable) && /pull_request:/.test(reusable));
  assert.ok(/bash scripts\/check-merge-conflict-markers\.sh/.test(reusable));
  assert.ok(!/setup-node|setup-python|pip install|npm /.test(reusable), "no dependencies");
  const prod = read("pages.yml");
  assert.ok(/merge-conflict-markers:\s*\n\s*uses: \.\/\.github\/workflows\/merge-conflict-markers\.yml/.test(prod));
  assert.ok(/deploy:\s*\n\s*needs: \[[^\]]*merge-conflict-markers[^\]]*\]/.test(prod), "production deploy waits for the check");
  assert.ok(/needs\.merge-conflict-markers\.result == 'success'/.test(prod));
  const staging = read("pages-staging.yml");
  assert.ok(/merge-conflict-markers:\s*\n\s*uses: \.\/\.github\/workflows\/merge-conflict-markers\.yml/.test(staging));
  assert.ok(/build:\s*\n\s*needs: merge-conflict-markers/.test(staging), "staging build waits for the check");
}

fs.rmSync(dir, { recursive: true, force: true });
console.log("check-merge-conflict-markers.test.js ok");
