// AstroImage admin Media tab: the entry is either an image or a timelapse, so only one field shows.
// In timelapse mode the first video frame goes into the hidden image input as the cover, and the
// zoom option is hidden (the server also saves zoom=False for timelapses).
document.addEventListener("DOMContentLoaded", () => {
  const image = document.querySelector('input[name="original_upload"]');
  const video = document.querySelector('input[name="timelapse"]');
  if (!image || !video) return;
  const clear = document.querySelector('input[name="timelapse-clear"]');
  const zoom = document.querySelector('input[name="zoom"]');
  const row = (el) => el && el.closest(".form-group");
  const imageRow = row(image);
  const videoRow = row(video);
  const zoomRow = row(zoom);
  if (!imageRow || !videoRow) return;

  const ERROR = "Nie udało się odczytać filmu — użyj MP4 (H.264) lub WebM.";
  // New records need a source: only the visible input is required (a hidden required one blocks submit).
  const sourceRequired = image.required;
  const zoomWas = zoom ? zoom.checked : false;
  let generated = null; // the cover File we put into the image input
  let token = 0; // invalidates stale extractions

  const note = document.createElement("div");
  note.className = "help-block text-red";
  note.hidden = true;
  video.insertAdjacentElement("afterend", note);

  const star = document.createElement("span");
  star.className = "text-red";
  star.textContent = "* ";
  const videoLabel = videoRow.querySelector("label");

  const toggle = document.createElement("div");
  toggle.className = "form-group";
  toggle.innerHTML =
    '<div class="row"><label class="col-sm-3 text-start">Rodzaj</label>' +
    '<div class="col-sm-9">' +
    '<label class="me-3"><input type="radio" name="media_kind_ui" value="image"> Zdjęcie</label> ' +
    '<label><input type="radio" name="media_kind_ui" value="timelapse"> Timelapse</label>' +
    "</div></div>";
  imageRow.before(toggle);
  const radio = (v) => toggle.querySelector(`input[value="${v}"]`);

  function dropGenerated() {
    if (generated && image.files[0] === generated) image.value = "";
    generated = null;
  }

  function setMode(mode) {
    const isVideo = mode === "timelapse";
    radio(mode).checked = true;
    imageRow.hidden = isVideo;
    videoRow.hidden = !isVideo;
    if (zoomRow) zoomRow.hidden = isVideo;
    if (zoom) zoom.checked = isVideo ? false : zoomWas;
    image.required = sourceRequired && !isVideo;
    video.required = sourceRequired && isVideo;
    if (videoLabel) {
      if (sourceRequired && isVideo) videoLabel.append(star);
      else star.remove();
    }
    note.hidden = true;
    if (isVideo) {
      if (image.files.length && image.files[0] !== generated) image.value = ""; // manual photo
      if (clear) clear.checked = false;
    } else {
      token++;
      dropGenerated();
      video.value = "";
      if (clear) clear.checked = true;
    }
  }

  function firstFrame(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const v = document.createElement("video");
      const done = (fn, arg) => {
        clearTimeout(timer);
        URL.revokeObjectURL(url);
        fn(arg);
      };
      const timer = setTimeout(() => done(reject, new Error("timeout")), 10000);
      v.muted = true;
      v.playsInline = true;
      v.preload = "auto";
      v.addEventListener("error", () => done(reject, new Error("decode")));
      v.addEventListener("loadeddata", () => {
        v.currentTime = Math.min(0.1, (v.duration || 0) / 2);
      });
      v.addEventListener("seeked", () => {
        if (!v.videoWidth) return done(reject, new Error("no frame"));
        const canvas = document.createElement("canvas");
        canvas.width = v.videoWidth;
        canvas.height = v.videoHeight;
        canvas.getContext("2d").drawImage(v, 0, 0);
        canvas.toBlob(
          (blob) => (blob ? done(resolve, blob) : done(reject, new Error("encode"))),
          "image/jpeg",
          0.92,
        );
      });
      v.src = url;
    });
  }

  video.addEventListener("change", async () => {
    const mine = ++token;
    note.hidden = true;
    dropGenerated();
    const file = video.files[0];
    if (!file) return;
    try {
      const blob = await firstFrame(file);
      if (mine !== token) return;
      const base = file.name.replace(/\.[^.]+$/, "");
      generated = new File([blob], `${base}-poster.jpg`, { type: "image/jpeg" });
      const dt = new DataTransfer();
      dt.items.add(generated);
      image.files = dt.files;
    } catch {
      if (mine !== token) return;
      video.value = "";
      note.textContent = ERROR;
      note.hidden = false;
    }
  });

  toggle.addEventListener("change", (e) => {
    if (e.target.name === "media_kind_ui") setMode(e.target.value);
  });

  // A saved timelapse, or a rejected one (its error must stay visible), opens in timelapse mode.
  const videoFailed = !!videoRow.querySelector(".errorlist");
  setMode(clear || videoFailed ? "timelapse" : "image");
});
