import os
import sys
import time

import jwt

secret = os.environ["GATEWAY_JWT_SECRET"]
sub = sys.argv[1] if len(sys.argv) > 1 else "demo"
ttl = int(sys.argv[2]) if len(sys.argv) > 2 else 3600  # seconds

now = int(time.time())
print(jwt.encode({"sub": sub, "iat": now, "exp": now + ttl}, secret, algorithm="HS256"))
