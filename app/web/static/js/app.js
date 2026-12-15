(function () {
  "use strict";

  var GENRE_COLORS = [
    "#ff4d8d",
    "#8b5cf6",
    "#22d3ee",
    "#fbbf24",
    "#34d399",
    "#fb7185",
    "#60a5fa",
    "#f472b6",
  ];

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

    var monthlyCanvas = document.getElementById("monthlyChart");
    if (monthlyCanvas) {
      destroyExisting(monthlyCanvas);
      new window.Chart(monthlyCanvas, {
        type: "bar",
        data: {
          labels: data.months || [],
          datasets: [
            {
              label: "Scrobbles",
              data: data.monthly || [],
              backgroundColor: "rgba(255, 77, 141, 0.72)",
              hoverBackgroundColor: "rgba(255, 77, 141, 0.95)",
              borderRadius: 8,
              borderSkipped: false,
              maxBarThickness: 34,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: { duration: 500 },
          plugins: {
            legend: { display: false },
            tooltip: {
              backgroundColor: "rgba(9, 9, 15, 0.95)",
              borderColor: "rgba(255, 255, 255, 0.12)",
              borderWidth: 1,
              padding: 10,
              displayColors: false,
            },
          },
          scales: {
            x: {
              grid: { display: false },
              border: { display: false },
              ticks: { color: "#a1a1aa", font: { size: 11, weight: "600" } },
            },
            y: {
              beginAtZero: true,
              grid: { color: "rgba(255, 255, 255, 0.06)" },
              border: { display: false },
              ticks: {
                color: "#71717a",
                precision: 0,
                font: { size: 11 },
              },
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
              hoverOffset: 8,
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
                color: "#d4d4d8",
                boxWidth: 10,
                boxHeight: 10,
                padding: 14,
                font: { size: 11 },
                usePointStyle: true,
                pointStyle: "circle",
              },
            },
          },
        },
      });
    }
  }

  document.addEventListener("DOMContentLoaded", buildCharts);

  // Re-initialise charts after HTMX swaps the dashboard partial.
  document.addEventListener("htmx:afterSwap", function (event) {
    if (event.target && event.target.id === "dashboard") {
      buildCharts();
    } else {
      buildCharts();
    }
  });
})();
