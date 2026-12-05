// Every page must request the same styles.css?v= so the stylesheet downloads once per release.
// When styles.css changes, bump the version on every page together.
var fs = require("fs");
var path = require("path");
var assert = require("assert");

function htmlFiles(dir) {
  var out = [];
  fs.readdirSync(dir, { withFileTypes: true }).forEach(function (entry) {
    var full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== "node_modules") out = out.concat(htmlFiles(full));
    } else if (entry.name.endsWith(".html")) {
      out.push(full);
    }
  });
  return out;
}

var versions = {};
htmlFiles(__dirname).forEach(function (file) {
  var html = fs.readFileSync(file, "utf8");
  var re = /styles\.css(\?v=([^"'&\s]+))?["']/g;
  var m;
  while ((m = re.exec(html))) {
    var rel = path.relative(__dirname, file);
    assert.ok(m[2], rel + " requests styles.css without a ?v= cache version");
    (versions[m[2]] = versions[m[2]] || []).push(rel);
  }
});

var found = Object.keys(versions);
assert.ok(found.length > 0, "at least one page loads styles.css");
assert.strictEqual(
  found.length,
  1,
  "all pages must share one styles.css version; found " + JSON.stringify(versions)
);
console.log("styles.css?v=" + found[0] + " on " + versions[found[0]].length + " pages");
