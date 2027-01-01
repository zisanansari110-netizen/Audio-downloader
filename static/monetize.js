/* monetize.js — drop-in ad units + donation button for ANILA Audio
 * Paste /static/monetize.js and add one <script> tag (see README notes in reply).
 * Everything is self-contained: no edits needed in script.js or style.css.
 */
(() => {
  "use strict";

  /* ============================================================
   * 1. CONFIG — fill these three values in
   * ============================================================ */
  const CONFIG = {
    // Your AdSense publisher id (from ads.txt / AdSense > Ads > By site)
    adClient: "ca-pub-XXXXXXXXXXXXXXXX",

    // Each ad: insert after one of these page anchors
    ads: [
      {
        slot: "0000000001",              // your ad slot id from AdSense
        anchor: "#audio-downloader .converter-card",
        after: true,                     // place right after the audio converter card
        label: "Advertisement"
      },
      {
        slot: "0000000002",
        anchor: "#video-converter .converter-card",
        after: true,
        label: "Advertisement"
      }
    ],

    // Donation / support link — Ko-fi, Buy Me a Coffee, PayPal.me, etc.
    support: {
      url: "https://ko-fi.com/YOURUSERNAME",
      label: "Support ANILA",
      note: "Buy me a coffee — it keeps the server running."
    }
  };

  /* ============================================================
   * 2. Styles (injected once)
   * ============================================================ */
  const injectStyles = () => {
    if (document.getElementById("anila-monetize-styles")) return;
    const style = document.createElement("style");
    style.id = "anila-monetize-styles";
    style.textContent = `
      .anila-ad {
        margin: 18px auto 0;
        max-width: 100%;
        text-align: center;
        min-height: 90px;
        display: flex;
        align-items: center;
        justify-content: center;
      }
      .anila-ad .ad-label {
        width: 100%;
        font-size: 11px;
        letter-spacing: .08em;
        text-transform: uppercase;
        opacity: .55;
        margin-bottom: 4px;
      }
      .anila-ad .adsbygoogle {
        display: block;
        width: 100%;
      }
      .anila-support {
        margin: 22px auto 0;
        padding: 18px 20px;
        border-radius: 14px;
        border: 1px solid rgba(255,255,255,.12);
        background: linear-gradient(180deg, rgba(120,160,255,.10), rgba(120,160,255,.02));
        display: flex;
        flex-wrap: wrap;
        gap: 14px 22px;
        align-items: center;
        justify-content: space-between;
      }
      .anila-support-copy strong { display: block; margin-bottom: 4px; }
      .anila-support-copy p { margin: 0; font-size: 14px; opacity: .8; }
      .anila-support .button { white-space: nowrap; }
      @media (max-width: 520px) {
        .anila-support { flex-direction: column; align-items: flex-start; }
        .anila-support .button { width: 100%; text-align: center; }
      }
    `;
    document.head.appendChild(style);
  };

  /* ============================================================
   * 3. Ad slot helper
   * ============================================================ */
  const insertAd = (ad, anchorSelector) => {
    const anchor = document.querySelector(anchorSelector);
    if (!anchor) return false;

    const wrap = document.createElement("div");
    wrap.className = "anila-ad";
    wrap.setAttribute("aria-label", ad.label || "Advertisement");

    const label = document.createElement("span");
    label.className = "ad-label";
    label.textContent = ad.label || "Advertisement";
    wrap.appendChild(label);

    const ins = document.createElement("ins");
    ins.className = "adsbygoogle";
    ins.style.display = "block";
    ins.setAttribute("data-ad-client", CONFIG.adClient);
    ins.setAttribute("data-ad-slot", ad.slot);
    ins.setAttribute("data-ad-format", "auto");
    ins.setAttribute("data-full-width-responsive", "true");
    wrap.appendChild(ins);

    anchor.parentNode.insertBefore(wrap, anchor.nextSibling);

    try {
      (window.adsbygoogle = window.adsbygoogle || []).push({});
    } catch (err) {
      // AdSense not loaded/approved yet — slot stays empty, page still works.
      console.warn("AdSense push skipped:", err);
    }
    return true;
  };

  /* ============================================================
   * 4. Donation card
   * ============================================================ */
  const insertSupport = () => {
    // Put the support card right after the video converter section, before footer.
    const target = document.querySelector("#video-converter") || document.querySelector(".site-footer");
    if (!target) return;

    const card = document.createElement("div");
    card.className = "anila-support";

    const copy = document.createElement("div");
    copy.className = "anila-support-copy";
    const strong = document.createElement("strong");
    strong.textContent = "Keep ANILA free and online";
    const p = document.createElement("p");
    p.textContent = CONFIG.support.note;
    copy.append(strong, p);

    const link = document.createElement("a");
    link.className = "button button-primary";
    link.href = CONFIG.support.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = CONFIG.support.label;

    card.append(copy, link);
    target.after(card);

    // Analytics hook — fires when someone clicks the support link
    link.addEventListener("click", () => {
      if (typeof window.gtag === "function") {
        window.gtag("event", "support_click", {
          link_url: CONFIG.support.url
        });
      }
    });
  };

  /* ============================================================
   * 5. Init
   * ============================================================ */
  const init = () => {
    injectStyles();

    if (!CONFIG.adClient || CONFIG.adClient.indexOf("XXXX") !== -1) {
      console.warn("monetize.js: set your AdSense adClient first.");
    } else {
      // Load AdSense only once, even if multiple ads are configured
      if (!document.querySelector('script[src*="pagead2.googlesyndication.com"]')) {
        const s = document.createElement("script");
        s.async = true;
        s.src = "https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=" + CONFIG.adClient;
        s.crossOrigin = "anonymous";
        document.head.appendChild(s);
      }
      CONFIG.ads.forEach((ad) => insertAd(ad, ad.anchor));
    }

    if (CONFIG.support && CONFIG.support.url && CONFIG.support.url.indexOf("YOURUSERNAME") === -1) {
      insertSupport();
    }
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
