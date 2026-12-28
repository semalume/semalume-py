import hashlib
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ROOT = os.path.dirname(REPO)
sys.path.insert(0, REPO)
import semalume_py  # noqa: E402

fixture_path = os.path.join(ROOT, "grammars/conformance/token-stream-digests.json")
if not os.path.isfile(fixture_path):
    print(f"token-stream digest parity: skipped (missing {fixture_path})")
    raise SystemExit(0)
fixture = json.load(open(fixture_path, encoding="utf-8"))
shard = os.environ.get("SEMALUME_PARITY_SHARD")
require_all = os.environ.get("SEMALUME_PARITY_REQUIRE_ALL") in ("1", "true")
failures = []
checked = 0
skipped = 0


def read(*parts):
    return open(os.path.join(ROOT, *parts), encoding="utf-8").read()


for language in fixture["languages"]:
    vectors = [
        vector for vector in fixture["vectors"]
        if vector["language"] == language and (shard is None or vector["shard"] == int(shard))
    ]
    if not vectors:
        continue
    try:
        grammar = read("build", "artifacts", "languages", language, f"{language}.parg.json")
        classification = read("build", "artifacts", "languages", language, f"{language}.smls.json")
    except FileNotFoundError:
        skipped += len(vectors)
        continue
    embedded = [
        {
            "language": dependency,
            "grammar_json": read("build", "artifacts", "languages", dependency, f"{dependency}.parg.json"),
            "classification_json": read("build", "artifacts", "languages", dependency, f"{dependency}.smls.json"),
        }
        for dependency in vectors[0].get("embedded", [])
    ]
    runtime = semalume_py.Runtime(grammar, classification, language, json.dumps(embedded) if embedded else None)
    for vector in vectors:
        stream = runtime.tokenize(vector["input"])
        actual = hashlib.sha256(stream.canonical_json.encode()).hexdigest()
        if actual != vector["stream_sha256"]:
            failures.append(f"{vector['name']}: expected {vector['stream_sha256']}, got {actual}")
        checked += 1

assert checked > 0, "digest parity checked no vectors"
if require_all:
    assert skipped == 0, f"skipped {skipped} vectors while SEMALUME_PARITY_REQUIRE_ALL is set"
assert not failures, "\n".join(failures)
print(f"token-stream digest parity: {checked} checked, {skipped} skipped")
