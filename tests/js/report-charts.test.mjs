import { readFileSync } from "node:fs";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";

const chartSelector = "[data-report-chart]";
const rows = { labels: ["Type B", "Type A", "Type C"], values: [null, 13, 8], series_label: "Count" };
let charts;

function mountPreview(data = rows) {
    document.body.innerHTML = `
        <section id="preview">
            <div data-report-chart-preview>
                <figure hidden><div data-report-chart-plot><canvas></canvas></div></figure>
                <p>— Suppressed value</p>
                <details open data-report-chart-table>Published table</details>
            </div>
        </section>`;
    const figure = document.querySelector("figure");
    figure.dataset.reportChart = JSON.stringify(data);
    return figure;
}

beforeAll(async () => {
    await import("../../src/static/js/statistics-charts.js");
    await import("../../src/static/js/report-charts.js");
});

beforeEach(() => {
    charts = new Map();
    const Chart = vi.fn(function (canvas, config) {
        const instance = { config, ctx: {}, destroy: vi.fn(() => charts.delete(canvas)) };
        charts.set(canvas, instance);
        return instance;
    });
    Chart.getChart = (canvas) => charts.get(canvas);
    vi.stubGlobal("Chart", Chart);
});

afterEach(() => {
    document.body.replaceChildren();
    vi.unstubAllGlobals();
});

it("uses published labels and values in their original order and makes nulls gaps", () => {
    const figure = mountPreview();
    document.dispatchEvent(new Event("DOMContentLoaded"));
    const [chart] = charts.values();

    expect(figure.hidden).toBe(false);
    expect(document.querySelector("details").open).toBe(false);
    expect(chart.config.data.labels).toEqual(rows.labels);
    expect(chart.config.data.datasets).toHaveLength(1);
    expect(chart.config.data.datasets[0].data).toEqual(rows.values);
    expect(chart.config.options.scales.x.stacked).toBeUndefined();
    expect(chart.config.options.scales.y.stacked).toBeUndefined();
    expect(chart.config.options.scales.y.ticks.callback(0)).toBe("Type B —");
    expect(chart.config.options.scales.y.ticks.callback(1)).toBe("Type A");
    expect(chart.config.options.plugins.tooltip.filter({ raw: null })).toBe(false);
    expect(chart.config.options.plugins.tooltip.filter({ raw: 13 })).toBe(true);
    expect(chart.config.options.scales.x.ticks.display).toBe(false);
});

it("replaces a chart during an HTMX swap without reinitializing the same canvas", () => {
    mountPreview();
    document.dispatchEvent(new Event("DOMContentLoaded"));
    const [original] = charts.values();
    document.dispatchEvent(new CustomEvent("htmx:beforeSwap", { detail: { target: document.querySelector("#preview") } }));
    expect(original.destroy).toHaveBeenCalledTimes(1);

    mountPreview({ ...rows, values: [null, 18, 8] });
    const detail = { target: document.querySelector("#preview") };
    document.dispatchEvent(new CustomEvent("htmx:afterSwap", { detail }));
    document.dispatchEvent(new CustomEvent("htmx:afterSwap", { detail }));
    expect(Chart).toHaveBeenCalledTimes(2);
    expect(charts.size).toBe(1);
    expect(document.querySelector(chartSelector).hidden).toBe(false);
});

it("keeps the chart when HTMX leaves the previous report in place", () => {
    mountPreview();
    document.dispatchEvent(new Event("DOMContentLoaded"));
    const [original] = charts.values();
    const detail = { target: document.querySelector("#preview"), shouldSwap: false };
    document.dispatchEvent(new CustomEvent("htmx:beforeSwap", { detail }));
    expect(original.destroy).not.toHaveBeenCalled();
    expect(charts.size).toBe(1);
});

it("disposes the previous canvas and remounts a restored report during history navigation", () => {
    const figure = mountPreview();
    document.dispatchEvent(new Event("DOMContentLoaded"));
    const [original] = charts.values();
    const cleanup = () => new CustomEvent("htmx:beforeCleanupElement", { bubbles: true });
    figure.closest("section").firstChild.dispatchEvent(cleanup());
    expect(original.destroy).not.toHaveBeenCalled();
    figure.querySelector("canvas").dispatchEvent(cleanup());
    expect(original.destroy).toHaveBeenCalledTimes(1);

    mountPreview();
    document.dispatchEvent(new Event("htmx:historyRestore"));
    expect(charts.size).toBe(1);
    expect(Chart).toHaveBeenCalledTimes(2);
});

it.each(["missing library", "invalid payload", "draw failure"])("keeps the open table for %s", (failure) => {
    const figure = mountPreview();
    if (failure === "missing library") vi.stubGlobal("Chart", undefined);
    if (failure === "invalid payload") figure.dataset.reportChart = "{";
    if (failure === "draw failure") Chart.mockImplementationOnce(() => { throw new Error("Cannot draw"); });

    document.dispatchEvent(new Event("DOMContentLoaded"));
    expect(figure.hidden).toBe(true);
    expect(document.querySelector("details").open).toBe(true);
});

it("has no HTTP data path for the report diagram", () => {
    const source = readFileSync("src/static/js/report-charts.js", "utf8");
    expect(source).not.toMatch(/\b(?:fetch|XMLHttpRequest)\b|\/chart-data\//);
});
