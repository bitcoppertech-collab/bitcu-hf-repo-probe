# SPDX-License-Identifier: Apache-2.0
"""Read-only probe of a Hugging Face model repository at a pinned commit.

It asks the Hub API for the file list of REPO at REVISION, checks that the API
answers for that exact commit, and downloads only the files you name (never
the weights unless you name them) into a NEW directory. Each downloaded file
is hashed and compared with what the API declared for it:

  - LFS files: sha256 against the declared LFS sha256
  - other files: git blob sha1 against the declared blobId, when the API gives one

The result is written to OUTDIR/probe.json. Standard library only.

usage: hf-repo-probe REPO REVISION OUTDIR [--file NAME ...] [--max-bytes N] [--base URL]
exit codes: 0 everything read and consistent
            4 the source is not what was asked for (other commit, missing file, hash or size mismatch)
            5 OUTDIR already exists (nothing is touched)
            6 network or file error (including a file larger than --max-bytes)
            2 usage
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "bitcu-hf-repo-probe/0.1"
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
REPO_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?$")


def fetch(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise OSError("more than %d bytes: %s" % (limit, url))
    return data


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def safe_name(name: str) -> bool:
    parts = name.split("/")
    return bool(name) and not name.startswith("/") and "\\" not in name and all(p not in ("", ".", "..") for p in parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hf-repo-probe", description=__doc__.split("\n")[0])
    ap.add_argument("repo")
    ap.add_argument("revision")
    ap.add_argument("outdir")
    ap.add_argument("--file", action="append", default=[])
    ap.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024)
    ap.add_argument("--base", default="https://huggingface.co")
    a = ap.parse_args(argv)
    if not REPO_ID.match(a.repo):
        print("not a repository id: %r" % a.repo, file=sys.stderr)
        return 2
    if not FULL_SHA.match(a.revision):
        print("REVISION must be a full 40-character commit hash, so the probe is pinned", file=sys.stderr)
        return 2
    bad = [n for n in a.file if not safe_name(n)]
    if bad:
        print("unsafe file name: %r" % bad[0], file=sys.stderr)
        return 2
    out = os.path.expanduser(a.outdir)
    if os.path.lexists(out):
        print("%s already exists: nothing touched" % out)
        return 5
    base = a.base.rstrip("/")
    os.makedirs(out)

    report = {"schema": "hf-repo-probe-1", "repo": a.repo, "revision": a.revision, "base": base,
              "problems": [], "files_listed": [], "files_downloaded": []}
    code = 0

    def problem(text: str, level: int) -> None:
        nonlocal code
        report["problems"].append(text)
        code = max(code, level)

    try:
        api_url = "%s/api/models/%s/revision/%s?blobs=true" % (base, a.repo, a.revision)
        raw = fetch(api_url, a.max_bytes)
        with open(os.path.join(out, "api.json"), "xb") as f:
            f.write(raw)
        report["api"] = {"url": api_url, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        api = json.loads(raw)
        answered = api.get("sha")
        report["api"]["answered_commit"] = answered
        if answered != a.revision:
            problem("the API answered for commit %r, not for the one asked" % answered, 4)
        siblings = {}
        for s in api.get("siblings") or []:
            name = s.get("rfilename")
            if not isinstance(name, str):
                continue
            lfs = s.get("lfs") if isinstance(s.get("lfs"), dict) else {}
            entry = {"name": name, "size": s.get("size"), "blob_id": s.get("blobId"), "lfs_sha256": lfs.get("sha256")}
            siblings[name] = entry
            report["files_listed"].append(entry)
        report["declared"] = {k: api.get(k) for k in ("id", "private", "gated", "lastModified", "library_name", "pipeline_tag")
                              if k in api}
        card = api.get("cardData") if isinstance(api.get("cardData"), dict) else {}
        report["declared"]["license"] = card.get("license")

        for name in a.file:
            entry = siblings.get(name)
            if entry is None:
                problem("%s is not in the file list of that commit" % name, 4)
                continue
            size = entry.get("size")
            if isinstance(size, int) and size > a.max_bytes:
                problem("%s is %d bytes, over --max-bytes: not downloaded" % (name, size), 6)
                continue
            url = "%s/%s/resolve/%s/%s" % (base, a.repo, a.revision, urllib.parse.quote(name))
            data = fetch(url, a.max_bytes)
            target = os.path.join(out, "files", *name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "xb") as f:
                f.write(data)
            got = {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                   "git_blob_sha1": git_blob_sha1(data)}
            if isinstance(size, int) and size != len(data):
                problem("%s: %d bytes downloaded, %d declared" % (name, len(data), size), 4)
            if entry.get("lfs_sha256"):
                got["check"] = "lfs_sha256"
                got["matches"] = entry["lfs_sha256"] == got["sha256"]
            elif entry.get("blob_id"):
                got["check"] = "git_blob_sha1"
                got["matches"] = entry["blob_id"] == got["git_blob_sha1"]
            else:
                got["check"] = "none: the API declared no hash for this file"
                got["matches"] = None
            if got["matches"] is False:
                problem("%s: hash differs from the one the API declared" % name, 4)
            report["files_downloaded"].append(got)
    except (urllib.error.URLError, OSError, ValueError) as e:
        problem("%s: %s" % (type(e).__name__, " ".join(str(e).split())[:300]), 6)

    report["exit_code"] = code
    report["what_this_does_not_prove"] = [
        "Hashes are compared with what the same Hub API declared. This checks the download, not the publisher.",
        "Files that were not named with --file were listed but not downloaded or hashed.",
        "A file with check 'none' was hashed but had nothing to be compared with.",
    ]
    with open(os.path.join(out, "probe.json"), "x", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print("%s @ %s" % (a.repo, a.revision))
    print("  files listed: %d · downloaded: %d · problems: %d" % (
        len(report["files_listed"]), len(report["files_downloaded"]), len(report["problems"])))
    for g in report["files_downloaded"]:
        state = {True: "ok", False: "MISMATCH", None: "not comparable"}[g["matches"]]
        print("  %-12s %s  %s  (%s)" % (state, g["sha256"], g["name"], g["check"].split(":")[0]))
    for p in report["problems"]:
        print("  PROBLEM: %s" % p)
    print("  %s" % os.path.join(out, "probe.json"))
    return code


if __name__ == "__main__":
    sys.exit(main())
