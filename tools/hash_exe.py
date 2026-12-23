"""打印构建产物路径、大小与 sha256，供发布 manifest 使用。"""
import hashlib
import os
import sys

path = sys.argv[1] if len(sys.argv) > 1 else os.path.join("dist", "ComfyUI启动器.exe")
if not os.path.exists(path):
    print("NOT FOUND:", path)
    sys.exit(1)
h = hashlib.sha256()
with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
        h.update(chunk)
print("FILE:", os.path.abspath(path))
print("SIZE MB: %.1f" % (os.path.getsize(path) / 1024 / 1024))
print("SHA256:", h.hexdigest())
