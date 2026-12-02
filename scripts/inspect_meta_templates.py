"""
List the templates Meta has for the account behind META_WHATSAPP_ACCESS_TOKEN.

  python -m scripts.inspect_meta_templates <waba_id>                 # all templates
  python -m scripts.inspect_meta_templates <waba_id> apology_temp    # one name (all its languages)

The WABA ID is in Meta Business Settings > WhatsApp accounts, or WhatsApp Manager > the number in the header.
"""
import sys
import httpx
from core.config import settings

BASE = f"https://graph.facebook.com/{settings.META_WHATSAPP_API_VERSION}"
TOKEN = settings.META_WHATSAPP_ACCESS_TOKEN
H = {"Authorization": f"Bearer {TOKEN}"}


def get(path, **params):
    r = httpx.get(f"{BASE}/{path}", headers=H, params=params, timeout=30)
    if r.status_code >= 400:
        print(f"ERROR {r.status_code} on {path}: {r.text}")
        sys.exit(1)
    return r.json()


def main():
    waba_id = sys.argv[1] if len(sys.argv) > 1 else None
    name = sys.argv[2] if len(sys.argv) > 2 else None

    phone = get(settings.META_WHATSAPP_PHONE_NUMBER_ID, fields="display_phone_number,verified_name,quality_rating")
    print(f"Sending number: {phone.get('display_phone_number')} ({phone.get('verified_name')})")

    if not waba_id:
        print("Pass the WhatsApp Business Account ID: python -m scripts.inspect_meta_templates <waba_id> [template_name]")
        return
    waba_ids = [waba_id]

    for waba in waba_ids:
        params = {"fields": "name,language,status,category", "limit": 200}
        if name:
            params["name"] = name
        data = get(f"{waba}/message_templates", **params).get("data", [])
        print(f"WABA {waba}: {len(data)} template(s)")
        for t in sorted(data, key=lambda t: (t["name"], t["language"])):
            print(f"  {t['name']:<40} {t['language']:<8} {t['status']:<10} {t.get('category')}")
        print()


if __name__ == "__main__":
    main()
