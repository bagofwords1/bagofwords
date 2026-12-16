# fake_kerberos — a simulated realm for sandboxes

`gssapi/` here is a stand-in for the `gssapi` Python package. It is **not
Kerberos** and is never installed with the app: put this directory on
`PYTHONPATH` in a sandbox that has no KDC, next to the real `requests-gssapi`,
to exercise everything above libkrb5. See
`docs/feedback-loops/starburst-kerberos.md` for the loop that uses it and
`tools/agent/fake_starburst_kerberos.py` for the coordinator that accepts its
tickets.
