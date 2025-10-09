# crypto_utils.py
import os
import logging
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import padding

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CryptoUtils")

# Use the same secret key as the server
SECRET_KEY = b"0123456789abcdef"  # 16 bytes = AES-128

def decrypt_data(encrypted_data: bytes, iv: bytes) -> bytes:
    if not hasattr(decrypt_data, "_logged_success"):
        decrypt_data._logged_success = False

    try:
        cipher = Cipher(algorithms.AES(SECRET_KEY), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()

        decrypted_padded = decryptor.update(encrypted_data) + decryptor.finalize()

        unpadder = padding.PKCS7(128).unpadder()
        data = unpadder.update(decrypted_padded) + unpadder.finalize()

        # Log success only once
        if not decrypt_data._logged_success:
            logger.info("Decryption successful")
            decrypt_data._logged_success = True

        return data
    except Exception as e:
        logger.exception("Decryption failed")
        raise e
