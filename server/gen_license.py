# gen_license.py
import json, rsa, base64, sys

def generate_license(private_key_path, license_data, output_path):
    with open(private_key_path, "rb") as f:
        private_key = rsa.PrivateKey.load_pkcs1(f.read())
    license_content = json.dumps(license_data, sort_keys=True).encode('utf-8')
    signature = rsa.sign(license_content, private_key, 'SHA-256')
    license_data['signature'] = base64.b64encode(signature).decode()
    with open(output_path, 'w') as f:
        json.dump(license_data, f, indent=4)

if __name__ == "__main__":
    # Example: python gen_license.py private.pem example.lic
    priv = sys.argv[1]
    out = sys.argv[2]
    license_data = {
    "license": "Cognisight Labs",
    "company_name": "Cognisight Labs",
    "mac_address": "",  # <- Leave empty or set as "UNASSIGNED"
    "max_channels": 14,
    "issue_date": "2025-07-23",
    "expiry_date": "2026-07-23",
    "license_id": "LIC-XYZ",
    "features": ["basic", "streaming"]
    }
    
    generate_license(priv, license_data, out)
    print(f"License generated: {out}")
