"""Vulture dead-code whitelist.

Read by the ops dead-code hook. Every name here is one vulture reports as dead
but which is called by something vulture cannot see. Real dead code should be
deleted, not whitelisted.
"""
# ruff: noqa: B018, F821
# B018: bare-name expressions are how vulture whitelists work.
# F821: these names are defined in other modules; only vulture reads this file.

_ = type("_", (), {})()

# CONTRACTS: http.server dispatches on these names.
_.server_version  # BaseHTTPRequestHandler reads it for the Server header
_.do_HEAD  # BaseHTTPRequestHandler calls do_<METHOD>
_.log_message  # BaseHTTPRequestHandler calls it for every request
_.daemon_threads  # ThreadingHTTPServer reads it when starting request threads
