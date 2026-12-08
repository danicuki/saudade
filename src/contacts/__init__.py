"""Saudade: a private, local map of the people in the owner's life."""

import os as _os

# The local model server (Ollama) must never be reached through a proxy: urllib honours
# http_proxy, which would send private correspondence to whatever proxy is configured.
_local = "127.0.0.1,localhost,::1"
for _var in ("no_proxy", "NO_PROXY"):
    _os.environ[_var] = ",".join(x for x in (_os.environ.get(_var, ""), _local) if x)

# Everything this process writes (the database and its WAL, exports, logs) is the owner's
# alone: other login accounts on the machine get no access (files 0600, folders 0700).
_os.umask(0o077)
