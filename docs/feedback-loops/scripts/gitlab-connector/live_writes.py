"""Live write-tool pass against the sandbox GitLab. Prints results, never tokens."""
import json, sys
from app.data_sources.clients.gitlab_client import GitLabClient
seed = json.load(open(sys.argv[1]))
mr = seed["merge_request"]; P = mr["project"]; IID = mr["iid"]
ok = []
def run(c, name, expect=True, **a):
    r = c.call_tool(name, a)
    s = json.dumps(r.get("data") if r["success"] else r.get("error"), default=str)
    flag = "PASS" if r["success"] == expect else "FAIL"
    ok.append(flag == "PASS")
    print(f"[{flag}] {name} success={r['success']}: {s[:300]}")
    return r
alice = GitLabClient(instance_url=seed["gitlab_url"], token=seed["users"]["alice"]["pat_api"], groups="analytics")
diff = run(alice, "get_merge_request_diff", project=P, iid=IID)
# pick an added line and a context line from the real diff
from app.data_sources.clients.gitlab_client import diff_line_position
d = diff["data"]["files"][0]
text = d.get("diff") or ""
added = next(n for n in range(1, 200) if diff_line_position(text, n, "new") and diff_line_position(text, n, "new")[0] is None)
context = next((n for n in range(1, 200) if (pos := diff_line_position(text, n, "new")) and pos[0] is not None), None)
print("added line", added, "context line", context, "file", d["new_path"])
run(alice, "comment_on_merge_request", project=P, iid=IID, body="Live check: overall looks right.")
lc = run(alice, "add_merge_request_line_comment", project=P, iid=IID, path=d["new_path"], line=added,
         body="Live check: comment on an added line.")
if context:
    run(alice, "add_merge_request_line_comment", project=P, iid=IID, path=d["new_path"], line=context,
        body="Live check: comment on a context line.")
run(alice, "add_merge_request_line_comment", expect=False, project=P, iid=IID, path=d["new_path"], line=999, body="x")
did = lc["data"]["discussion_id"]
run(alice, "reply_to_discussion", project=P, iid=IID, discussion_id=did, body="Live check: reply.")
run(alice, "resolve_discussion", project=P, iid=IID, discussion_id=did, resolved=True)
disc = run(alice, "list_merge_request_discussions", project=P, iid=IID)
run(alice, "approve_merge_request", project=P, iid=IID)
run(alice, "approve_merge_request", project=P, iid=IID, approve=False)
iss = run(alice, "create_issue", project=P, title="Live check issue", description="Created by the live loop.")
run(alice, "comment_on_issue", project=P, iid=iss["data"]["iid"], body="Live check: issue comment.")
run(alice, "create_merge_request", project=P, source_branch="exclude-refunds", title="dup", expect=False)
# scope: alice's connection scoped to analytics cannot write to platform even via URL
run(alice, "create_issue", expect=False, project=seed["gitlab_url"] + "/platform/infra/-/issues", title="nope")
# read-only token cannot write
ro = GitLabClient(instance_url=seed["gitlab_url"], token=seed["users"]["alice"]["pat_read"])
print("RO test:", ro.test_connection()["message"])
run(ro, "comment_on_merge_request", expect=False, project=P, iid=IID, body="must not post")
# bob (member of platform only) cannot see analytics
bob = GitLabClient(instance_url=seed["gitlab_url"], token=seed["users"]["bob"]["pat_api"])
run(bob, "get_project", expect=False, project=P)
run(bob, "comment_on_merge_request", expect=False, project=P, iid=IID, body="must not post")
# Verify SSL on and no CA: certificate error message
import os
print("ALL PASS" if all(ok) else f"FAILURES: {ok.count(False)}")
