import io

p = "C:/Users/ILHAM COMPUTER/Desktop/audio-downloder/templates/page.html"
s = io.open(p, encoding="utf-8").read()
old = '<p class="contact-profile">{% if contact_email %}Email: <a href="mailto:{{ contact_email }}">{{ contact_email }}</a> · {% endif %}Official Instagram: <a href="{{ instagram_url }}" target="_blank" rel="noopener noreferrer">{{ instagram_handle }} on Instagram</a></p>'
new = '<p class="contact-profile">{% if contact_email %}Email: <a href="mailto:{{ contact_email }}">{{ contact_email }}</a> · {% endif %}Official Instagram: <a href="https://www.instagram.com/_zishan_110/" target="_blank" rel="noopener noreferrer">@zishan_110 on Instagram</a></p>'
assert old in s, "pattern not found"
s = s.replace(old, new)
io.open(p, "w", encoding="utf-8").write(s)
print("patched")
