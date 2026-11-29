"""Agent sandboxes: containers where a report's agent runs code.

A second, separate tier from the in-process code sandbox in
``app/ai/code_execution/sandbox/``. Nothing here runs until an organization's
admin turns the feature on (see :mod:`app.services.sandbox.feature`).

Importing this package must stay cheap: it is imported by existing code at the
feature's connection points (settings payload, router, tool catalog, role
editor, scheduler) whether or not any organization uses the feature. The SSH and gRPC
libraries are only ever imported lazily, by the driver registry and the
runtime client, when a sandbox is actually used.
"""
