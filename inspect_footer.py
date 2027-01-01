import io

p = "C:/Users/ILHAM COMPUTER/Desktop/audio-downloder/templates/base.html"
s = io.open(p, encoding="utf-8", errors="replace").read()
i = s.find("instagram-link")
print(s[i - 600:i + 900])
