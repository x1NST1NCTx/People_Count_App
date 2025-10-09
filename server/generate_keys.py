import rsa

# Generate new keys
(public_key, private_key) = rsa.newkeys(2048)

# Save the keys
with open("private.pem", "wb") as priv_file:
    priv_file.write(private_key.save_pkcs1())
with open("public.pem", "wb") as pub_file:
    pub_file.write(public_key.save_pkcs1())

print("Keys generated: private.pem, public.pem")
