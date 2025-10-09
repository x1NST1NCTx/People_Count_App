# crypto_utils.py
import os
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import padding
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CryptoUtils")

# Use the same secret key as the server
SECRET_KEY = b"0123456789abcdef"  # 16 bytes = AES-128

def encrypt_data(data: bytes) -> tuple:
    try:
        iv = os.urandom(16)
        cipher = Cipher(algorithms.AES(SECRET_KEY), modes.CBC(iv), backend=default_backend())
        encryptor = cipher.encryptor()
        padder = padding.PKCS7(128).padder()

        padded_data = padder.update(data) + padder.finalize()
        encrypted = encryptor.update(padded_data) + encryptor.finalize()
        logger.info("Encryption successful")
        return encrypted, iv
    except Exception as e:
        logger.exception("Encryption failed")
        raise e
