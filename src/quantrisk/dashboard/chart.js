const money = new Intl.NumberFormat("en-US", {maximumSignificantDigits: 7});
const time = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "UTC",
});

export function markChart(canvas, empty) {
  let marks = [];
  const context = canvas.getContext("2d");
  const style = getComputedStyle(canvas);
  const color = (token) => style.getPropertyValue(token).trim();

  function draw() {
    if (!marks.length) return;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = width * scale;
    canvas.height = height * scale;
    context.scale(scale, scale);
    const low = Math.min(...marks.map((mark) => mark[1]));
    const high = Math.max(...marks.map((mark) => mark[1]));
    const pad = (high - low) * 0.13 || high * 0.001;
    const ticks = Array.from({length: 5}, (_, tick) => (low - pad) + (high - low + 2 * pad) * (1 - tick / 4));
    context.font = "11px ui-monospace, monospace";
    const labelWidth = Math.max(...ticks.map((price) => context.measureText(money.format(price)).width));
    const left = 5, right = width - labelWidth - 12, top = 10, bottom = height - 31;
    const first = marks[0][0], last = marks.at(-1)[0];
    const x = (stamp) => first === last ? (left + right) / 2 : left + (stamp - first) / (last - first) * (right - left);
    const y = (price) => bottom - (price - low + pad) / (high - low + 2 * pad) * (bottom - top);
    context.fillStyle = color("--muted");
    context.strokeStyle = color("--edge");
    for (let tick = 0; tick <= 4; tick += 1) {
      const ordinate = top + tick * (bottom - top) / 4;
      const price = ticks[tick];
      context.beginPath();
      context.moveTo(left, ordinate);
      context.lineTo(right, ordinate);
      context.stroke();
      context.fillText(money.format(price), right + 8, ordinate + 3);
    }
    const tickCount = width < 430 ? 2 : 4;
    context.textAlign = "center";
    for (let tick = 0; tick <= (first === last ? 0 : tickCount); tick += 1) {
      const stamp = first + tick / tickCount * (last - first);
      context.fillText(time.format(stamp), Math.max(29, x(stamp)), height - 9);
    }

    context.strokeStyle = color("--accent");
    context.lineWidth = 2;
    context.lineJoin = "round";
    context.beginPath();
    marks.forEach(([stamp, price, gap], index) => {
      if (index === 0 || gap) context.moveTo(x(stamp), y(price));
      else context.lineTo(x(stamp), y(price));
    });
    context.stroke();
    context.fillStyle = color("--accent");
    context.beginPath();
    context.arc(x(last), y(marks.at(-1)[1]), 3.5, 0, Math.PI * 2);
    context.fill();
  }

  new ResizeObserver(draw).observe(canvas);
  return (data) => {
    marks = data;
    empty.hidden = Boolean(marks.length);
    canvas.hidden = !marks.length;
    if (marks.length) {
      canvas.setAttribute("aria-label", `Recorded marks from ${money.format(marks[0][1])} to ${money.format(marks.at(-1)[1])}, ${marks.length} observations`);
    }
    draw();
  };
}
