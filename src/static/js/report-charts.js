/* Report charts render the published values embedded in the report panel. */
(function () {
  "use strict";

  function mountChart(figure) {
    const plot = figure.querySelector("[data-report-chart-plot]");
    const canvas = plot.querySelector("canvas");
    const table = figure.closest("[data-report-chart-preview]").querySelector("[data-report-chart-table]");
    const Chart = window.Chart;
    if (!Chart) {
      figure.hidden = true;
      table.open = true;
      return;
    }
    if (Chart.getChart(canvas)) return;

    try {
      const { labels, values, series_label: seriesLabel } = JSON.parse(figure.dataset.reportChart);
      if (!labels.length || labels.length !== values.length) throw new Error("Empty or mismatched report diagram");

      const style = getComputedStyle(canvas);
      plot.style.height = Math.max(200, labels.length * 30) + "px";
      figure.hidden = false;
      const chart = new Chart(canvas, {
        type: "bar",
        data: {
          labels,
          datasets: [{ label: seriesLabel, data: values, backgroundColor: style.getPropertyValue("--accent").trim() }],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          plugins: {
            legend: { display: false },
            tooltip: { filter: (item) => Number.isFinite(item.raw) },
          },
          scales: {
            // The numeric axis controls geometry only; exact values are available
            // in the tooltip and in the table.
            x: { beginAtZero: true, ticks: { display: false }, grid: { display: false } },
            y: {
              grid: { display: false },
              ticks: {
                autoSkip: false,
                color: style.color,
                font: { family: style.fontFamily },
                callback: (index) => values[index] === null ? labels[index] + " —" : labels[index],
              },
            },
          },
        },
      });
      if (!chart.ctx) throw new Error("Report diagram requires a canvas context");
      table.open = false;
    } catch {
      Chart.getChart(canvas)?.destroy();
      figure.hidden = true;
      table.open = true;
    }
  }

  function mountCharts(root) {
    root.querySelectorAll("[data-report-chart]").forEach(mountChart);
  }

  document.addEventListener("DOMContentLoaded", () => mountCharts(document));
  document.addEventListener("htmx:afterSwap", (event) => mountCharts(event.detail.target));
  // History restores also remove canvases, without a regular beforeSwap event.
  document.addEventListener("htmx:beforeCleanupElement", (event) => {
    if (event.target.matches?.("[data-report-chart] canvas")) window.Chart?.getChart(event.target)?.destroy();
  });
  document.addEventListener("htmx:historyRestore", () => mountCharts(document));
}());
