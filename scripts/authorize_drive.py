"""One-time Google sign-in for GOOGLE_AUTH_MODE=oauth. Run: python -m scripts.authorize_drive"""
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

from app.config import Settings
from app.connectors.google_drive import SCOPES, write_private


def main() -> int:
    settings = Settings.from_env()
    client = Path(settings.oauth_client_file)
    if not client.is_file():
        print(f"OAuth client file not found at '{client}'. See 'Connect Google Drive' in the README.")
        return 1
    creds = InstalledAppFlow.from_client_secrets_file(str(client), SCOPES).run_local_server(port=0)
    write_private(Path(settings.oauth_token_file), creds.to_json())
    print(f"Signed in. Token saved to {settings.oauth_token_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
