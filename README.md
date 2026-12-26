# Soundform Studio

A single-file, static video-to-audio converter. The interface and conversion logic are in [`index.html`](./index.html); FFmpeg WebAssembly converts files locally in the browser to MP3 or WAV.

## Deploy

No build step, Python, Flask, or server configuration is needed. Publish `index.html` as the site root on GitHub Pages, Netlify, or another static host.

The page loads pinned FFmpeg packages and the single-threaded WebAssembly core from jsDelivr when a user starts a conversion. An internet connection is required to load these libraries the first time. Media files are read and converted in the browser and are not uploaded to the hosting service. SharedArrayBuffer and special cross-origin-isolation headers are not required.

## Use

1. Choose or drop an MP4, MOV, MKV, WebM, or AVI file up to 200 MB.
2. Select MP3 or WAV and start conversion.
3. Preview the result and download the automatically prepared audio file.

Conversion speed and maximum practical file size depend on the user's device and browser memory. Only convert media you own or are authorized to use.
