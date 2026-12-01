import importlib.util, os
spec = importlib.util.spec_from_file_location("pc", "yingdao_portal_cookie.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print("主密钥可取:", bool(mod.master_key(mod.chrome_roots()[0])) if mod.chrome_roots() else "无 Chrome 目录")
key = mod.master_key(mod.chrome_roots()[0])
if key:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    blob = b"v10" + nonce + AESGCM(key).encrypt(nonce, b"WDK_SECRET=hello", None)
    print("解密回环:", mod.decrypt_value(blob, key))
