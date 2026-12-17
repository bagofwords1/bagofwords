import json, sys
from app.data_sources.clients.gitlab_client import GitLabClient
seed = json.load(open(sys.argv[1]))
alice = seed["users"]["alice"]
c = GitLabClient(instance_url=seed["gitlab_url"], token=alice["pat_api"], auth_type="token")
print("TEST", c.test_connection())
def run(name, **a):
    r = c.call_tool(name, a)
    s = json.dumps(r.get("data") if r["success"] else r, default=str)
    print(f"--- {name} ok={r['success']}: {s[:400]}")
    return r
mr = seed["merge_request"]
run("list_projects")
run("get_project", project=mr["project"])
run("list_files", project=mr["project"], recursive=True)
run("read_file", project=mr["project"], path="models/marts/fct_revenue.sql")
run("search", query="refunded", scope="blobs")
run("search", query="revenue", scope="blobs", project=mr["project"])
run("list_merge_requests")
run("get_merge_request", project=mr["project"], iid=mr["iid"])
run("get_merge_request_diff", project=mr["project"], iid=mr["iid"])
run("list_merge_request_discussions", project=mr["project"], iid=mr["iid"])
run("list_issues")
run("get_issue", project=mr["project"], iid=seed["issues"]["models"][0])
run("list_branches", project=mr["project"])
run("list_commits", project=mr["project"])
run("compare", project=mr["project"], from_ref="main", to_ref="exclude-refunds")
run("list_pipelines", project=mr["project"])
run("get_project", project=seed["projects"]["infra"]["path"])
run("search", query="Rotate", scope="issues")
