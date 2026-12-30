# Messages
ENTER = 'ENTER'
ALLOW = 'ALLOW'
RELEASE = 'RELEASE'
# Process behaviors
ACTIVE = 'ACTIVE'
PASSIVE = 'PASSIVE'
BEHAVIOR_TYPES = [ACTIVE, PASSIVE]
# Crash detection
HEARTBEAT = 'HEARTBEAT'
HEARTBEAT_INTERVAL = 1  # seconds between own heartbeats
CRASH_TIMEOUT = 10  # initial seconds of silence after which a peer is suspected to have crashed
