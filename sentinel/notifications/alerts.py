"""
The kinds of alert Sentinel sends. Each one can be switched off in Settings.
"""

ALERT_TYPES = {
    "failed": "Container failed",
    "failed_again": "Failed again after recovery",
    "recovered": "Container recovered",
    "cannot_recover": "Cannot be recovered automatically",
    "memory_leak": "Possible memory leak",
}

# Messages that are not alerts about a container: never sent out, never switched off.
SYSTEM_KINDS = ("info",)
