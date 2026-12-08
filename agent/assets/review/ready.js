// Ready to send page: click-to-edit, Copy (plain text), Copy whole email (rich HTML with a
// plain-text fallback), Copy image (PNG). Event delegation, so it keeps working after htmx swaps.
(function () {
  if (window.readyBound) return;
  window.readyBound = true;

  function toast(text, bad) {
    var t = document.getElementById("toast");
    if (!t) return;
    t.textContent = text;
    t.className = "toast show" + (bad ? " bad" : "");
    clearTimeout(window.toastTimer);
    window.toastTimer = setTimeout(function () { t.className = "toast"; }, 2200);
  }

  function plain(el) {
    return (el.innerText || el.textContent || "").trim();
  }

  async function copyText(text) {
    await navigator.clipboard.writeText(text);
  }

  // The clipboard takes PNG only: a JPEG card is redrawn on a canvas first.
  async function pngBlob(url) {
    var res = await fetch(url, { cache: "no-store" });
    var blob = await res.blob();
    if (blob.type === "image/png") return blob;
    var bmp = await createImageBitmap(blob);
    var canvas = document.createElement("canvas");
    canvas.width = bmp.width;
    canvas.height = bmp.height;
    canvas.getContext("2d").drawImage(bmp, 0, 0);
    return await new Promise(function (ok) { canvas.toBlob(ok, "image/png"); });
  }

  function edit(id, on) {
    var box = document.getElementById(id);
    if (!box) return;
    var form = box.querySelector(".rb-form");
    var text = box.querySelector(".rb-text");
    if (!form) return;
    form.hidden = !on;
    text.hidden = on;
    if (on) {
      var area = form.querySelector("textarea");
      area.focus();
      area.setSelectionRange(area.value.length, area.value.length);
    }
  }

  document.addEventListener("click", async function (e) {
    var el = e.target.closest("[data-copy],[data-copy-image],[data-edit],[data-cancel],#copy-email");
    if (!el) return;
    try {
      if (el.dataset.copy) {
        await copyText(plain(document.querySelector(el.dataset.copy)));
        toast("Copied");
      } else if (el.dataset.copyImage) {
        // A promise inside ClipboardItem keeps the click's permission while the image loads.
        await navigator.clipboard.write([
          new ClipboardItem({ "image/png": pngBlob(el.dataset.copyImage) }),
        ]);
        toast("Image copied");
      } else if (el.dataset.edit) {
        if (e.target.closest("a")) return; // a link inside the text still opens
        edit(el.dataset.edit, true);
      } else if (el.dataset.cancel) {
        edit(el.dataset.cancel, false);
      } else if (el.id === "copy-email") {
        var html = document.getElementById("copy-html").innerHTML.trim();
        var text = document.getElementById("copy-text").value.trim();
        if (window.ClipboardItem) {
          await navigator.clipboard.write([
            new ClipboardItem({
              "text/html": new Blob([html], { type: "text/html" }),
              "text/plain": new Blob([text], { type: "text/plain" }),
            }),
          ]);
        } else {
          await copyText(text);
        }
        toast("Email copied without images: add images with the image buttons");
      }
    } catch (err) {
      toast("Could not copy: " + err.message, true);
    }
  });

  // Esc cancels an edit; Cmd/Ctrl+Enter saves it.
  document.addEventListener("keydown", function (e) {
    var form = e.target.closest && e.target.closest(".rb-form");
    if (!form) return;
    if (e.key === "Escape") edit(form.closest(".rb").id, false);
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) form.requestSubmit();
  });
})();
