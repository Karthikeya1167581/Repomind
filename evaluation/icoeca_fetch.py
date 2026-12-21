"""ICOECA revision: fetch GitHub's commit attribution for every default-branch
commit, and the merge commit of every merged PR. Resumable (cursor checkpoints).
Writes data/raw/<name>/github/commit_authors.jsonl and pr_merge_commits.jsonl.
The token is read from .env and never printed or written.
Usage: python3 -m evaluation.icoeca_fetch [owner/name ...]   (default: repos_round2.txt)
"""
import json, sys, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def token():
    for line in (ROOT / ".env").read_text(encoding="utf-8", errors="ignore").splitlines():
        k, _, v = line.partition("=")
        if k.strip() in ("GITHUB_TOKENS", "GITHUB_TOKEN") and v.strip():
            return v.strip().split(",")[0].strip()
    raise SystemExit("no GitHub token in .env")

TOK = token()

def gql(query, variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    for attempt in range(8):
        req = urllib.request.Request("https://api.github.com/graphql", data=body,
                                     headers={"Authorization": f"bearer {TOK}", "Content-Type": "application/json",
                                              "User-Agent": "repomind-icoeca"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read())
            if "errors" in data and not data.get("data"):
                msg = str(data["errors"])[:200]
                if "RATE_LIMITED" in msg:
                    time.sleep(60); continue
                raise RuntimeError(msg)
            return data["data"]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and attempt == 0 and e.code == 401:
                raise SystemExit("GitHub token rejected (401): create a new token and update .env")
            time.sleep(min(60, 2 ** attempt))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(min(60, 2 ** attempt))
    raise RuntimeError("GraphQL failed after retries")

HISTORY = """query($o:String!,$n:String!,$c:String){repository(owner:$o,name:$n){defaultBranchRef{target{... on Commit{
 history(first:100,after:$c){pageInfo{hasNextPage endCursor} nodes{oid author{user{login}}}}}}}}}"""
PRS = """query($o:String!,$n:String!,$c:String){repository(owner:$o,name:$n){
 pullRequests(states:MERGED,first:100,after:$c){pageInfo{hasNextPage endCursor} nodes{number mergeCommit{oid}}}}}"""

def paged(repo, kind, query, extract, out):
    owner, name = repo.split("/")
    ck = out.with_suffix(".checkpoint.json")
    state = json.loads(ck.read_text()) if ck.exists() else {"cursor": None, "done": False, "pages": 0}
    if state["done"]:
        return state["pages"]
    with out.open("a", encoding="utf-8") as f:
        while True:
            conn = extract(gql(query, {"o": owner, "n": name, "c": state["cursor"]}))
            for node in conn["nodes"]:
                f.write(json.dumps(node) + "\n")
            f.flush()
            state["pages"] += 1
            state["cursor"] = conn["pageInfo"]["endCursor"]
            state["done"] = not conn["pageInfo"]["hasNextPage"]
            ck.write_text(json.dumps(state))
            if state["done"]:
                return state["pages"]

def main():
    repos = sys.argv[1:] or [l.split("#")[0].strip() for l in (ROOT / "repos_round2.txt").read_text().splitlines()
                             if l.split("#")[0].strip()]
    for repo in repos:
        d = ROOT / "data" / "raw" / repo.split("/")[1] / "github"
        t = time.time()
        a = paged(repo, "commits", HISTORY, lambda x: x["repository"]["defaultBranchRef"]["target"]["history"],
                  d / "commit_authors.jsonl")
        b = paged(repo, "prs", PRS, lambda x: x["repository"]["pullRequests"], d / "pr_merge_commits.jsonl")
        print(f"{repo}: {a} commit pages, {b} PR pages, {time.time()-t:.0f}s", flush=True)
    print("FETCH DONE", flush=True)

if __name__ == "__main__":
    main()
