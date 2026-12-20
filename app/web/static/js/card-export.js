(function () {
  "use strict";

  function postToParent(message) {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(message, window.location.origin);
    }
  }

  function postReady() {
    postToParent({ type: "rewind:card-ready" });
  }

  window.addEventListener("message", function (event) {
    if (event.origin !== window.location.origin) {
      return;
    }
    var data = event.data || {};
    if (data.type !== "rewind:export") {
      return;
    }
    var requestId = data.id;
    if (!window.htmlToImage || typeof window.htmlToImage.toPng !== "function") {
      postToParent({
        type: "rewind:export-error",
        id: requestId,
        message: "html-to-image is not loaded",
      });
      return;
    }
    var width = data.width || document.body.scrollWidth;
    var height = data.height || document.body.scrollHeight;
    window.htmlToImage
      .toPng(document.body, {
        width: width,
        height: height,
        pixelRatio: 1,
        cacheBust: false,
        backgroundColor: "#04123f",
      })
      .then(function (dataUrl) {
        postToParent({ type: "rewind:export-done", id: requestId, ok: true, dataUrl: dataUrl });
      })
      .catch(function (error) {
        postToParent({
          type: "rewind:export-error",
          id: requestId,
          message: String((error && error.message) || error),
        });
      });
  });

  if (document.readyState === "complete") {
    postReady();
  } else {
    window.addEventListener("load", postReady, { once: true });
  }
})();
