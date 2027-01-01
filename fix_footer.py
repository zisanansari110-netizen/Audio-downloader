import io

p = "C:/Users/ILHAM COMPUTER/Desktop/audio-downloder/templates/base.html"
s = io.open(p, encoding="utf-8").read()

old_instagram = '<a class="instagram-link" href="{{ instagram_url }}" target="_blank" rel="noopener noreferrer" aria-label="Open Instagram profile {{ instagram_handle }}"><img class="instagram-avatar" src="/static/instagram-profile.jpg" alt="" width="28" height="28"><span>{{ instagram_handle }}</span></a>'
new_instagram = '<a class="instagram-link" href="https://www.instagram.com/_zishan_110/" target="_blank" rel="noopener noreferrer" aria-label="Open Instagram profile @zishan_110"><img class="instagram-avatar" src="/static/instagram-profile.jpg" alt="" width="28" height="28"><span>@zishan_110</span></a>'
assert old_instagram in s, "instagram markup not found"
s = s.replace(old_instagram, new_instagram)

old_support = '{% if support_url %}<a href="{{ support_url }}" target="_blank" rel="noopener noreferrer">Support</a>{% endif %}'
assert old_support in s, "support markup not found"
s = s.replace(old_support, "")

io.open(p, "w", encoding="utf-8").write(s)
print("patched")
