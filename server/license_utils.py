# license_utils.py
import json, rsa, base64
from helpers import get_mac_address
import os

def load_public_key(pubkey_path="public.pem"):
    with open(pubkey_path, "rb") as f:
        return rsa.PublicKey.load_pkcs1(f.read())

def verify_license(license_path, public_key_path="public.pem", private_key_path=None):
    # Load license
    with open(public_key_path, "rb") as f:
        public_key = rsa.PublicKey.load_pkcs1(f.read())
    with open(license_path, "r") as f:
        license_data = json.load(f)

    signature = base64.b64decode(license_data['signature'])
    unsigned_data = {k: license_data[k] for k in license_data if k != 'signature'}
    signed_bytes = json.dumps(unsigned_data, sort_keys=True).encode('utf-8')
    try:
        rsa.verify(signed_bytes, signature, public_key)
    except rsa.VerificationError:
        print("Invalid license signature")
        return None

    # MAC binding logic
    actual_mac = get_mac_address()

    if not license_data.get('mac_address'):
        # First run automatic MAC binding (if private key available locally)
        if private_key_path and os.path.exists(private_key_path):
            print("Binding license to MAC:", actual_mac)
            license_data["mac_address"] = actual_mac
            # Remove old signature and re-sign
            license_data.pop("signature", None)
            with open(private_key_path, "rb") as f:
                private_key = rsa.PrivateKey.load_pkcs1(f.read())
            # Re-sign the license
            unsigned_data = {k: license_data[k] for k in license_data if k != 'signature'}
            signed_bytes = json.dumps(unsigned_data, sort_keys=True).encode('utf-8')
            signature = rsa.sign(signed_bytes, private_key, 'SHA-256')
            license_data["signature"] = base64.b64encode(signature).decode()
            with open(license_path, "w") as f:
                json.dump(license_data, f, indent=4)
            print("License file has been permanently MAC-bound.")
        else:
            print("MAC is not bound and this system cannot re-sign. Please contact administrator.")
            return None

    # Always enforce MAC binding for further runs:
    licensed_mac = license_data['mac_address'].upper()
    if actual_mac != licensed_mac:
        print(f"License MAC mismatch! This machine's MAC: {actual_mac}, license is for: {licensed_mac}")
        return None
    return license_data