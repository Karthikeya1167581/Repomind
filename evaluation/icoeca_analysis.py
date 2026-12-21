"""ICOECA revision: full GitHub-attribution identity linking and verification of
squash-merge "(#N)" links. Reads the files written by evaluation/icoeca_fetch.py.
Outputs (one row per repo):
  results/round2/attributed_identity.csv  linkage + rho/risk changes under full attribution
  results/round2/squash_verification.csv  subject-derived links checked against PR merge commits
Usage: python3 -m evaluation.icoeca_analysis owner/name [...]
"""
import json, re, sys
from analysis.data import load_activity
from evaluation import identity_reference_merge as irm
from evaluation.stats import RESULTS, connect_ro, _upsert_row as upsert_row
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUFFIX = re.compile(r"\(#(\d+)\)\s*$")
F_ID = ["repo", "human_commits", "linked_conservative", "linked_attributed", "linked_either",
        "pct_conservative", "pct_attributed", "pct_either", "developer_ids_merged_away", "conflicting_developer_ids",
        "rho_files_hhi", "files_compared", "rho_components_hhi", "components_compared",
        "risk_components", "risk_levels_changed", "risk_level_changes"]
F_SQ = ["repo", "nonmerge_commits", "suffix_commits", "verified", "other_commit_of_merged_pr", "not_merged_pr",
        "pct_verified", "already_linked_via_pr_commit", "all_prs", "prs_with_files_before", "prs_with_files_after",
        "pct_prs_with_files_before", "pct_prs_with_files_after"]

def jl(p):
    seen = {}
    if p.exists():
        for line in p.open(encoding="utf-8"):
            if line.strip():
                o = json.loads(line); seen[o.get("oid") or o.get("number")] = o
    return seen

def pct(a, b): return round(100 * a / b, 1) if b else None

def run(repo):
    name = repo.split("/")[1]
    gh = ROOT / "data" / "raw" / name / "github"
    authors = {k: ((v.get("author") or {}).get("user") or {}).get("login") for k, v in jl(gh / "commit_authors.jsonl").items()}
    merges = {v["number"]: (v.get("mergeCommit") or {}).get("oid") for v in jl(gh / "pr_merge_commits.jsonl").values()}
    conn = connect_ro()
    try:
        rows = conn.execute("""SELECT c.commit_id, c.subject, c.is_merge, d.developer_id, d.github_login, d.is_bot, d.identity_confidence
                               FROM commit_ c LEFT JOIN developer d ON d.developer_id = c.author_developer_id
                               WHERE c.repository_id = ?""", (repo,)).fetchall()
        dev_logins = {r["developer_id"]: r["github_login"] for r in rows if r["developer_id"]}
        pr_linked = {r[0] for r in conn.execute("""SELECT pc.commit_id FROM pr_commit pc JOIN pull_request p
                      ON p.pr_id = pc.pr_id WHERE p.repository_id = ?""", (repo,))}
        with_files = {r[0] for r in conn.execute("""SELECT DISTINCT cf.commit_id FROM commit_file cf JOIN commit_ c
                      ON c.commit_id = cf.commit_id WHERE c.repository_id = ?""", (repo,))}
        prs = conn.execute("SELECT pr_id, github_number FROM pull_request WHERE repository_id = ?", (repo,)).fetchall()
        pr_files = {r[0] for r in conn.execute("""SELECT DISTINCT p.pr_id FROM pull_request p JOIN pr_commit pc
                      ON pc.pr_id = p.pr_id JOIN commit_file cf ON cf.commit_id = pc.commit_id
                      WHERE p.repository_id = ?""", (repo,))}
        activity = load_activity(conn, repo)
    finally:
        conn.close()
    # --- identity
    human = [r for r in rows if r["developer_id"] and not r["is_bot"]]
    cases, cons, attr, either = [], 0, 0, 0
    for r in human:
        login = authors.get(r["commit_id"])
        if login and login.lower().endswith("[bot]"):
            login = None
        c, a = r["identity_confidence"] == "high", bool(login)  # conservative = paper definition (no-reply link)
        cons += c; attr += a; either += (c or a)
        cases.append({"in_database": 1, "is_bot": 0, "github_login": login or "", "repomind_developer_id": r["developer_id"]})
    mapping, conflicts = irm.reference_mapping(cases, dev_logins)
    merged_ids = {mapping.get(d, d) for d in dev_logins}
    row = {"repo": repo, "human_commits": len(human), "linked_conservative": cons, "linked_attributed": attr,
           "linked_either": either, "pct_conservative": pct(cons, len(human)), "pct_attributed": pct(attr, len(human)),
           "pct_either": pct(either, len(human)), "developer_ids_merged_away": len(dev_logins) - len(merged_ids),
           "conflicting_developer_ids": conflicts}
    row.update(irm.compare(activity, irm.remap_activity(activity, mapping)))
    upsert_row(RESULTS / "attributed_identity.csv", F_ID, row, "repo")
    # --- squash-merge suffixes
    nonmerge = [r for r in rows if not r["is_merge"]]
    ver = other = notpr = linked = 0
    for r in nonmerge:
        m = SUFFIX.search(r["subject"] or "")
        if not m:
            continue
        n = int(m.group(1))
        linked += r["commit_id"] in pr_linked
        if n not in merges: notpr += 1
        elif merges[n] == r["commit_id"]: ver += 1
        else: other += 1
    suffix = ver + other + notpr
    before = after = 0
    for p in prs:  # same definition as the paper's PR->files rate: all PRs
        b = p["pr_id"] in pr_files
        mc = merges.get(p["github_number"])
        before += b
        after += b or (mc in with_files if mc else False)
    sq = {"repo": repo, "nonmerge_commits": len(nonmerge), "suffix_commits": suffix, "verified": ver,
          "other_commit_of_merged_pr": other, "not_merged_pr": notpr, "pct_verified": pct(ver, suffix),
          "already_linked_via_pr_commit": linked, "all_prs": len(prs), "prs_with_files_before": before,
          "prs_with_files_after": after, "pct_prs_with_files_before": pct(before, len(prs)),
          "pct_prs_with_files_after": pct(after, len(prs))}
    upsert_row(RESULTS / "squash_verification.csv", F_SQ, sq, "repo")
    print(f"{repo}: linked {row['pct_conservative']}% -> {row['pct_either']}% | rho files {row.get('rho_files_hhi')} "
          f"| risk changed {row.get('risk_levels_changed')}/{row.get('risk_components')} | suffix verified "
          f"{ver}/{suffix} | PR->files {sq['pct_prs_with_files_before']}% -> {sq['pct_prs_with_files_after']}%", flush=True)

if __name__ == "__main__":
    for repo in sys.argv[1:]:
        run(repo)
