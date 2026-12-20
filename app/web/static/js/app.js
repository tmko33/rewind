(function () {
  "use strict";

  var CYAN = "#24e3ff";
  var PINK = "#ff3ea5";
  var WHITE = "#f7fbff";
  var ICE = "#dff6ff";
  var AXIS = "#a5d8ff";
  var GRID = "rgba(120, 220, 255, 0.12)";
  var GENRE_COLORS = [
    "#24e3ff",
    "#4a7dff",
    "#f7fbff",
    "#ff3ea5",
    "#8fe9ff",
    "#173fd6",
    "#b9dcff",
    "#ff9bd2",
  ];
  var FONT_FAMILY = "'Barlow', 'Segoe UI', sans-serif";

  var TOOLTIP = {
    backgroundColor: "rgba(3, 13, 46, 0.96)",
    borderColor: "rgba(36, 227, 255, 0.55)",
    borderWidth: 1,
    cornerRadius: 0,
    padding: 10,
    titleColor: WHITE,
    bodyColor: ICE,
    displayColors: false,
    titleFont: { family: FONT_FAMILY, size: 12, weight: "700" },
    bodyFont: { family: FONT_FAMILY, size: 12, weight: "600" },
    callbacks: {
      label: function (context) {
        return context.parsed.y + " scrobbles";
      },
    },
  };

  function readChartData() {
    var node = document.getElementById("rewind-chart-data");
    if (!node) {
      return null;
    }
    try {
      return JSON.parse(node.textContent || "{}");
    } catch (error) {
      return null;
    }
  }

  function destroyExisting(canvas) {
    if (window.Chart && typeof window.Chart.getChart === "function") {
      var existing = window.Chart.getChart(canvas);
      if (existing) {
        existing.destroy();
      }
    }
  }

  function buildCharts() {
    var data = readChartData();
    if (!data || typeof window.Chart === "undefined") {
      return;
    }

    window.Chart.defaults.font.family = FONT_FAMILY;
    window.Chart.defaults.color = AXIS;

    var monthlyCanvas = document.getElementById("monthlyChart");
    if (monthlyCanvas) {
      destroyExisting(monthlyCanvas);
      var monthly = data.monthly || [];
      var maxMonthValue = Math.max.apply(null, monthly.concat([0]));
      var maxMonthIndex = monthly.indexOf(maxMonthValue);
      new window.Chart(monthlyCanvas, {
        type: "bar",
        data: {
          labels: data.months || [],
          datasets: [
            {
              label: "Scrobbles",
              data: monthly,
              backgroundColor: monthly.map(function (_, index) {
                return index === maxMonthIndex && maxMonthValue > 0 ? PINK : "rgba(36, 227, 255, 0.82)";
              }),
              hoverBackgroundColor: WHITE,
              borderRadius: 0,
              borderSkipped: false,
              maxBarThickness: 38,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: { duration: 450 },
          plugins: {
            legend: { display: false },
            tooltip: TOOLTIP,
          },
          scales: {
            x: {
              grid: { display: false },
              border: { display: false },
              ticks: { color: AXIS, font: { size: 11, weight: "700" } },
            },
            y: {
              beginAtZero: true,
              grid: { color: GRID },
              border: { display: false },
              ticks: { color: AXIS, precision: 0, font: { size: 11, weight: "600" } },
            },
          },
        },
      });
    }

    var hourCanvas = document.getElementById("hourChart");
    if (hourCanvas) {
      destroyExisting(hourCanvas);
      var hours = data.hours || [];
      var peakHour = data.peak_hour;
      var hourLabels = hours.map(function (_, hour) {
        return (hour < 10 ? "0" + hour : String(hour)) + ":00";
      });
      new window.Chart(hourCanvas, {
        type: "bar",
        data: {
          labels: hourLabels,
          datasets: [
            {
              label: "Scrobbles",
              data: hours,
              backgroundColor: hours.map(function (_, hour) {
                return hour === peakHour ? PINK : "rgba(36, 227, 255, 0.82)";
              }),
              hoverBackgroundColor: WHITE,
              borderRadius: 0,
              borderSkipped: false,
              barPercentage: 0.86,
              categoryPercentage: 0.92,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: { duration: 450 },
          plugins: {
            legend: { display: false },
            tooltip: {
              backgroundColor: TOOLTIP.backgroundColor,
              borderColor: TOOLTIP.borderColor,
              borderWidth: TOOLTIP.borderWidth,
              cornerRadius: TOOLTIP.cornerRadius,
              padding: TOOLTIP.padding,
              titleColor: TOOLTIP.titleColor,
              bodyColor: TOOLTIP.bodyColor,
              displayColors: TOOLTIP.displayColors,
              titleFont: TOOLTIP.titleFont,
              bodyFont: TOOLTIP.bodyFont,
              callbacks: {
                title: function (items) {
                  return "Hour " + items[0].label;
                },
                label: function (context) {
                  return context.parsed.y + " scrobbles";
                },
              },
            },
          },
          scales: {
            x: {
              grid: { display: false },
              border: { display: false },
              ticks: {
                color: AXIS,
                maxRotation: 0,
                autoSkip: true,
                maxTicksLimit: 8,
                font: { size: 11, weight: "600" },
              },
            },
            y: {
              beginAtZero: true,
              grid: { color: GRID },
              border: { display: false },
              ticks: { color: AXIS, precision: 0, font: { size: 11, weight: "600" } },
            },
          },
        },
      });
    }

    var genreCanvas = document.getElementById("genreChart");
    if (genreCanvas) {
      destroyExisting(genreCanvas);
      var genres = data.genres || [];
      new window.Chart(genreCanvas, {
        type: "doughnut",
        data: {
          labels: genres.map(function (item) {
            return item.name;
          }),
          datasets: [
            {
              data: genres.map(function (item) {
                return item.value;
              }),
              backgroundColor: genres.map(function (_, index) {
                return GENRE_COLORS[index % GENRE_COLORS.length];
              }),
              borderWidth: 0,
              hoverOffset: 6,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          cutout: "62%",
          plugins: {
            legend: {
              position: "bottom",
              labels: {
                color: ICE,
                boxWidth: 9,
                boxHeight: 9,
                padding: 12,
                font: { family: FONT_FAMILY, size: 11, weight: "600" },
                usePointStyle: true,
                pointStyle: "rect",
              },
            },
            tooltip: {
              backgroundColor: TOOLTIP.backgroundColor,
              borderColor: TOOLTIP.borderColor,
              borderWidth: TOOLTIP.borderWidth,
              cornerRadius: TOOLTIP.cornerRadius,
              padding: TOOLTIP.padding,
              titleColor: TOOLTIP.titleColor,
              bodyColor: TOOLTIP.bodyColor,
              displayColors: TOOLTIP.displayColors,
              titleFont: TOOLTIP.titleFont,
              bodyFont: TOOLTIP.bodyFont,
            },
          },
        },
      });
    }
  }

  function downloadDataUrl(dataUrl, filename) {
    var link = document.createElement("a");
    link.href = dataUrl;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  function initSharePanel() {
    var panel = document.querySelector("[data-share-panel]");
    if (!panel || panel.getAttribute("data-share-bound") === "1") {
      return;
    }
    panel.setAttribute("data-share-bound", "1");
    var status = panel.querySelector("[data-share-status]");
    var year = panel.getAttribute("data-share-year") || "";
    var user = panel.getAttribute("data-share-user") || "";

    function setStatus(message, isError) {
      if (!status) {
        return;
      }
      status.textContent = message || "";
      status.classList.toggle("is-error", Boolean(isError));
    }

    panel.addEventListener("click", function (event) {
      var button = event.target.closest("[data-share-download]");
      if (!button || button.disabled) {
        return;
      }
      var card = button.getAttribute("data-card");
      var width = parseInt(button.getAttribute("data-card-width"), 10) || 1080;
      var height = parseInt(button.getAttribute("data-card-height"), 10) || 1920;
      var cardEl = button.closest(".share-card");
      var labelEl = cardEl ? cardEl.querySelector(".share-copy strong") : null;
      var label = labelEl ? labelEl.textContent : card;
      var requestId = "card-" + Date.now() + "-" + Math.random().toString(36).slice(2);
      var iframe = document.createElement("iframe");
      iframe.setAttribute("aria-hidden", "true");
      iframe.setAttribute("tabindex", "-1");
      iframe.style.cssText =
        "position:fixed;left:-200vw;top:0;border:0;width:" +
        width +
        "px;height:" +
        height +
        "px;";
      var finished = false;
      var timer = null;

      function cleanup() {
        finished = true;
        if (timer) {
          clearTimeout(timer);
        }
        window.removeEventListener("message", onMessage);
        if (iframe.parentNode) {
          iframe.parentNode.removeChild(iframe);
        }
        button.disabled = false;
      }

      function onMessage(message) {
        if (
          finished ||
          message.source !== iframe.contentWindow ||
          message.origin !== window.location.origin
        ) {
          return;
        }
        var data = message.data || {};
        if (data.type === "rewind:card-ready") {
          iframe.contentWindow.postMessage(
            { type: "rewind:export", id: requestId, width: width, height: height },
            window.location.origin
          );
        } else if (data.type === "rewind:export-done" && data.id === requestId) {
          if (data.dataUrl) {
            var filename = "rewind-" + year + "-" + card.replace(/_/g, "-") + ".png";
            downloadDataUrl(data.dataUrl, filename);
            setStatus("Saved " + filename, false);
          } else {
            setStatus("Could not render the card.", true);
          }
          cleanup();
        } else if (data.type === "rewind:export-error" && data.id === requestId) {
          setStatus("Could not render the card: " + (data.message || "unknown error"), true);
          cleanup();
        }
      }

      button.disabled = true;
      setStatus("Rendering " + label + " PNG in your browser...", false);
      window.addEventListener("message", onMessage);
      timer = setTimeout(function () {
        if (!finished) {
          setStatus("The card renderer timed out. Reload the page and try again.", true);
          cleanup();
        }
      }, 45000);
      var url =
        "/cards/" + encodeURIComponent(year) + "/" + encodeURIComponent(card) +
        (user ? "?user=" + encodeURIComponent(user) : "");
      iframe.src = url;
      panel.appendChild(iframe);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    buildCharts();
    initSharePanel();
  });
  document.addEventListener("htmx:afterSwap", function () {
    buildCharts();
    initSharePanel();
  });
})();
