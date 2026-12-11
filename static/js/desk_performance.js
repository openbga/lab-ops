// The table remains the source of the weekly figures, including for assistive technology.
(function () {
  "use strict";
  document.querySelectorAll(".vr-performance-line").forEach(function (chart) {
    var ctx = chart.getContext("2d");
    var weeks = Array.from(chart.closest(".vr-performance").querySelectorAll("tr[data-week]"));
    var shares = weeks.map(function (row) { return parseFloat(row.dataset.share); });
    if (!ctx || !shares.some(Number.isFinite)) return;
    chart.hidden = false;

    function draw() {
      var width = chart.clientWidth, height = chart.clientHeight;
      if (!width || !height) return;
      var ratio = window.devicePixelRatio || 1;
      chart.width = width * ratio;
      chart.height = height * ratio;
      ctx.scale(ratio, ratio);
      var style = getComputedStyle(chart);
      ctx.fillStyle = ctx.strokeStyle = style.color;
      ctx.font = "bold 12px " + style.fontFamily;
      ctx.lineWidth = 2;
      var maximum = Math.max(100, ...shares.filter(Number.isFinite).map(Math.ceil));
      var left = ctx.measureText(maximum + "%").width + 12;
      var step = (width - left - 24) / (weeks.length - 1);
      ctx.fillText(maximum + "%", 0, 13);
      ctx.fillText("0%", 0, height - 23);
      ctx.textAlign = "center";
      var previous;
      weeks.forEach(function (row, i) {
        var x = left + step * i;
        if (step >= 50 || i === 0 || i === weeks.length - 1) {
          ctx.fillText(row.dataset.week, x, height - 3);
        }
        // A week with no denominator breaks the line. Keep isolated values visible.
        if (!Number.isFinite(shares[i])) {
          previous = null;
          return;
        }
        var y = 9 + (height - 36) * (1 - shares[i] / maximum);
        if (previous) {
          ctx.beginPath();
          ctx.moveTo(previous.x, previous.y);
          ctx.lineTo(x, y);
          ctx.stroke();
        }
        ctx.beginPath();
        ctx.arc(x, y, 3.5, 0, Math.PI * 2);
        ctx.fill();
        previous = {x: x, y: y};
      });
    }

    new ResizeObserver(draw).observe(chart);
    new MutationObserver(draw).observe(document.documentElement, {attributeFilter: ["data-bs-theme"]});
    document.fonts.ready.then(draw);
  });
}());
