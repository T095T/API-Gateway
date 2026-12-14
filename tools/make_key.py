import hashlib
import secrets
import sys

name = sys.argv[1] if len(sys.argv) > 1 else "demo"
key = "gw_" + secrets.token_urlsafe(32)
digest = hashlib.sha256(key.encode()).hexdigest()

print("API key (give it to the client, shown only once):")
print(" ", key)
print("\nAdd this under `keys:` in config/api_keys.yaml:")
print(f'  {digest}: {{client: "{name}", enabled: true}}')
