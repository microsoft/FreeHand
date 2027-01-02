"use strict";
// Word, Excel and PowerPoint previews. The server (freehand/office) sends plain data; every node here is created with
// createElement and filled with textContent, so a document can never add markup, script or a stylesheet of its own.
const freehandOffice = (() => {
  const SVG = "http://www.w3.org/2000/svg";
  const PX = 96 / 72;
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const svg = (tag, attrs) => {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, value);
    return node;
  };
  // Office fonts are often absent; name the metric-compatible and platform faces that stand in for them.
  const FACES = [
    [/mono|courier|consol|menlo/i, 'ui-monospace, Menlo, Consolas, "Liberation Mono", monospace'],
    [/cambria|times|georgia|garamond|palatino|book antiqua|serif|song|sun|ming|mincho|kai|\u5b8b|\u660e|\u6977/i,
      'Caladea, "Times New Roman", "Songti SC", SimSun, "Noto Serif CJK SC", serif'],
    [/./, 'Carlito, "Helvetica Neue", Arial, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'],
  ];
  const paint = (node, css) => {
    for (const [key, value] of Object.entries(css || {})) {
      if (!/^[a-zA-Z]+$/.test(key) || typeof value !== "string" || /url\(|@import|expression/i.test(value)) continue;
      node.style[key] = key === "fontFamily" ? `${value}, ${FACES.find(([test]) => test.test(value))[1]}` : value;
    }
    return node;
  };
  // Document text is marked raw so the page never translates it. Our own words inside it are translated here.
  const said = (node, text) => {
    node.dataset.said = text;
    node.textContent = freehandI18n.tr(text);
    return node;
  };
  const LABELS = { chart: "Chart", diagram: "Diagram", picture: "Picture", object: "Embedded object", shape: "Shape" };
  const frame = (kind, title) => {
    const node = make("div", "of-frame");
    node.append(said(make("span", "of-frame-kind"), LABELS[kind] || LABELS.object));
    if (title) node.append(make("span", "of-frame-title raw", title));
    return node;
  };
  const button = (cls, label, content, action) => {
    const node = make("button", cls);
    if (content !== undefined) node.append(content);
    node.type = "button";
    node.title = label;
    node.setAttribute("aria-label", label);
    node.addEventListener("click", action);
    return node;
  };
  const zoomer = (state, apply) => {
    const box = make("span", "of-zoom");
    const label = make("span", "of-zoom-value raw");
    const set = (value) => {
      state.zoom = Math.max(0.5, Math.min(3, Math.round(value * 10) / 10));
      label.textContent = `${Math.round(state.zoom * 100)}%`;
      apply();
    };
    box.append(button("of-zoom-btn", "Zoom out", icon("minus"), () => set((state.zoom || 1) - 0.1)), label,
               button("of-zoom-btn", "Zoom in", icon("plus"), () => set((state.zoom || 1) + 0.1)));
    label.textContent = `${Math.round((state.zoom || 1) * 100)}%`;
    return box;
  };
  const watch = (node, ctx, action) => {
    let queued = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(queued);                 // lay out in the next frame, not inside the observer's own pass
      queued = requestAnimationFrame(() => { if (node.isConnected && node.clientWidth) action(); });
    });
    observer.observe(node);
    ctx.dispose.push(() => observer.disconnect());
  };

  // ---- runs and paragraphs, shared by documents and slides ------------------------------------------------------
  function inline(run, ctx) {
    if (run.br) return make("br");
    if (run.tab) return make("span", "of-tabstop", "\t");
    if (run.page) return null;
    if (run.img) {
      const img = make("img", "of-img");
      img.src = ctx.url(run.img);
      img.alt = run.alt || "";
      img.decoding = "async";
      img.style.width = `${run.w}pt`;
      img.style.height = `${run.h}pt`;
      if (run.float) img.style.float = run.float;
      if (run.block) img.classList.add("of-img-block", `of-${run.block}`);
      return img;
    }
    if (run.chart) {
      const node = chartBox(run.chart, run.w * PX, run.h * PX, "of-inline");
      node.style.width = `${run.w}pt`;
      node.style.height = `${run.h}pt`;
      return node;
    }
    if (run.frame) {
      const node = frame(run.frame);
      node.style.width = `${run.w}pt`;
      node.style.height = `${run.h}pt`;
      return node;
    }
    if (run.field) {
      const node = paint(make("span", "of-field", "1"), run.css);
      node.dataset.field = run.field;
      return node;
    }
    const href = /^(https?:|mailto:)/i.test(run.href || "") ? run.href : "";
    const node = paint(make(href ? "a" : "span", null, run.x), run.css);
    if (href) {
      node.href = href;
      node.target = "_blank";
      node.rel = "noopener noreferrer";
    }
    return node;
  }
  function paragraph(item, ctx, tag) {
    const node = paint(paint(make(tag, "of-p"), item.font), item.css);
    const mark = item.list || item.bullet;
    if (mark) {
      const bullet = paint(make("span", "of-mark", mark.x), mark.css);
      bullet.style.minWidth = `${mark.w}pt`;
      node.append(bullet);
    }
    for (const run of item.runs) {
      const child = inline(run, ctx);
      if (child) node.append(child);
    }
    if (!item.runs.length) {
      node.append(make("br"));
      if (item.empty) node.style.fontSize = item.empty;
    }
    return node;
  }

  // ---- charts ---------------------------------------------------------------------------------------------------
  // Drawn from the values Office cached in the file; the server picked the value scale and formatted its labels.
  const ruler = document.createElement("canvas").getContext("2d");
  function chartView(data, W, H) {
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "of-chart", role: "img" });
    if (data.title) root.setAttribute("aria-label", data.title);
    const INK = "#595959", fs = Math.max(7, Math.min(data.size * PX, H / 12, W / 24));
    const wide = (value, size = fs) => {
      ruler.font = `${size}px sans-serif`;
      return ruler.measureText(value).width;
    };
    const add = (tag, attrs) => root.appendChild(svg(tag, attrs));
    const text = (x, y, value, attrs) => {
      add("text", { x, y, "font-size": fs, fill: INK, ...attrs }).textContent = value;
    };
    let top = 8, left = 8, right = W - 8, bottom = H - 8;
    if (data.title) {
      const size = Math.max(9, Math.min(data.titleSize * PX, H / 8, W / 14));
      text(W / 2, top + size, data.title, { "font-size": size, "text-anchor": "middle" });
      top += size * 1.7;
    }
    const round = data.kind === "pie" || data.kind === "doughnut";
    const keys = round ? data.cats.map((name, i) => [name, data.series[0].colors[i]])
      : data.series.map((item) => [item.name, item.color]);
    if (data.legend && keys.length) {
      const mark = fs * 0.8, beside = data.legend !== "t" && data.legend !== "b";
      const widths = keys.map(([name]) => wide(name) + mark + 18);
      const width = Math.min(W * 0.32, Math.max(...widths) - 6);
      let x = !beside ? Math.max(left, (W - widths.reduce((a, b) => a + b, 0)) / 2)
        : data.legend === "l" ? left : right - width;
      let y = !beside ? (data.legend === "t" ? top : bottom - mark)
        : top + Math.max(0, (bottom - top - keys.length * fs * 1.5) / 2);
      keys.forEach(([name, color], i) => {
        if (beside ? y > bottom - fs : x + widths[i] > right + 18) return;
        add("rect", { x, y, width: mark, height: mark, fill: color });
        text(x + mark + 5, y + mark - 1, name);
        if (beside) y += fs * 1.5; else x += widths[i];
      });
      if (data.legend === "t") top += fs * 1.8;
      else if (data.legend === "b") bottom -= fs * 1.8;
      else if (data.legend === "l") left += width + 8;
      else right -= width + 8;
    }
    if (round) {
      const only = data.series[0], values = only.values.map((value) => Math.max(0, value || 0));
      const total = values.reduce((a, b) => a + b, 0) || 1;
      const cx = (left + right) / 2, cy = (top + bottom) / 2;
      const r = Math.max(4, Math.min(right - left, bottom - top) / 2 - 4);
      const inner = data.kind === "doughnut" ? r * (data.hole || 50) / 100 : 0;
      const at = (angle, radius) => `${cx + Math.cos(angle) * radius} ${cy + Math.sin(angle) * radius}`;
      let angle = -Math.PI / 2;
      values.forEach((value, i) => {
        if (!value) return;
        const sweep = Math.min(value / total * Math.PI * 2, Math.PI * 2 - 1e-4), end = angle + sweep;
        const big = sweep > Math.PI ? 1 : 0;
        add("path", {
          d: `M${at(angle, r)} A${r} ${r} 0 ${big} 1 ${at(end, r)} L${at(end, inner)} `
            + `A${inner} ${inner} 0 ${big} 0 ${at(angle, inner)} Z`,
          fill: only.colors[i], stroke: "#fff", "stroke-width": 1,
        });
        const label = data.percent ? `${Math.round(value / total * 100)}%` : only.texts?.[i];
        if (label && sweep > 0.25) {
          const middle = angle + sweep / 2, out = inner ? (r + inner) / 2 : r * 0.68;
          text(cx + Math.cos(middle) * out, cy + Math.sin(middle) * out + fs * 0.35, label,
               { "text-anchor": "middle", fill: "#fff" });
        }
        angle = end;
      });
      return root;
    }
    const flat = Boolean(data.across), axis = data.axis, span = axis.max - axis.min || 1;
    const n = Math.max(1, data.cats.length), plot = data.kind === "scatter";
    const tickW = data.bare ? 0 : Math.max(...axis.ticks.map(([, label]) => wide(label)));
    const catW = Math.max(0, ...data.cats.map((name) => wide(name)));
    if (data.valueTitle && !flat) {
      const turned = `translate(${left + fs} ${(top + bottom) / 2}) rotate(-90)`;
      add("text", { "font-size": fs, fill: INK, "text-anchor": "middle", transform: turned })
        .textContent = data.valueTitle;
      left += fs * 1.6;
    }
    if (data.axisTitle && !flat) {
      text((left + right) / 2, bottom - 2, data.axisTitle, { "text-anchor": "middle" });
      bottom -= fs * 1.5;
    }
    const x0 = left + (flat ? Math.min(catW, (right - left) * 0.35) : tickW) + 7;
    const x1 = right - (flat ? tickW / 2 + 2 : 4);
    const y0 = top + fs * 0.6, y1 = bottom - fs * 1.7;
    const pw = Math.max(1, x1 - x0), ph = Math.max(1, y1 - y0);
    const along = (value) => {
      const part = (Math.max(axis.min, Math.min(axis.max, value)) - axis.min) / span;
      return flat ? x0 + part * pw : y1 - part * ph;
    };
    for (const [value, label] of axis.ticks) {
      const p = along(value);
      if (data.grid) {
        const ends = flat ? { x1: p, x2: p, y1: y0, y2: y1 } : { x1: x0, x2: x1, y1: p, y2: p };
        add("line", { ...ends, stroke: "#d9d9d9" });
      }
      if (data.bare) continue;
      if (flat) text(p, y1 + fs * 1.3, label, { "text-anchor": "middle" });
      else text(x0 - 6, p + fs * 0.35, label, { "text-anchor": "end" });
    }
    const edge = data.kind === "area" && n > 1;      // an area runs from the first category to the last, edge to edge
    const band = (flat ? ph : pw) / (edge ? n - 1 : n);
    const centre = (i) => (flat ? y1 - band * (i + 0.5) : x0 + band * (edge ? i : i + 0.5));
    const zero = along(0);
    add("line", { ...(flat ? { x1: zero, x2: zero, y1: y0, y2: y1 } : { x1: x0, x2: x1, y1: zero, y2: zero }),
                  stroke: "#bfbfbf" });
    if (plot) {
      const xs = data.xaxis, wideX = xs.max - xs.min || 1;
      for (const [value, label] of xs.ticks) {
        text(x0 + (value - xs.min) / wideX * pw, y1 + fs * 1.3, label, { "text-anchor": "middle" });
      }
    } else {
      const every = Math.max(1, Math.ceil((flat ? fs * 1.25 : catW + 8) / band));
      data.cats.forEach((name, i) => {
        if (i % every) return;
        if (flat) text(x0 - 6, centre(i) + fs * 0.35, name, { "text-anchor": "end" });
        else text(centre(i), y1 + fs * 1.3, name, { "text-anchor": "middle" });
      });
    }
    const kindOf = (item) => item.kind || data.kind;
    const stacked = (item) => Boolean(data.stack) && !item.kind;
    const totals = data.stack === "percent" && data.cats.map((_, i) => data.series
      .reduce((sum, item) => sum + (stacked(item) ? Math.abs(item.values[i] || 0) : 0), 0));
    const part = (item, i) => {
      const value = item.values[i];
      return value == null ? null : totals && stacked(item) ? (totals[i] ? value / totals[i] : 0) : value;
    };
    const up = new Float64Array(n), down = new Float64Array(n);
    const bars = data.series.filter((item) => kindOf(item) === "bar");
    const lanes = data.stack ? 1 : Math.max(1, bars.length), thick = band / (lanes + 1.5);
    bars.forEach((item, k) => {
      for (let i = 0; i < n; i += 1) {
        const value = part(item, i);
        if (value == null) continue;
        let from = 0;
        if (stacked(item)) {
          const sums = value >= 0 ? up : down;
          from = sums[i];
          sums[i] += value;
        }
        const a = along(from), b = along(from + value), lane = data.stack ? 0 : k;
        const start = flat ? centre(i) + lanes * thick / 2 - (lane + 1) * thick
          : centre(i) - lanes * thick / 2 + lane * thick;
        add("rect", flat ? { x: Math.min(a, b), y: start, width: Math.abs(b - a), height: thick, fill: item.color }
          : { x: start, y: Math.min(a, b), width: thick, height: Math.abs(b - a), fill: item.color });
        if (!item.texts?.[i]) continue;
        if (flat) text(Math.max(a, b) + 3, start + thick / 2 + fs * 0.35, item.texts[i]);
        else text(start + thick / 2, Math.min(a, b) - 3, item.texts[i], { "text-anchor": "middle" });
      }
    });
    const heap = new Float64Array(n);
    for (const item of data.series) {
      const kind = kindOf(item);
      if (kind === "bar") continue;
      const points = item.values.map((_, i) => {
        const value = kind === "scatter" ? item.values[i] : part(item, i);
        const x = kind === "scatter" ? item.x?.[i] : i;
        if (value == null || x == null) return null;
        const base = stacked(item) ? heap[i] : 0;
        if (stacked(item)) heap[i] += value;
        const px = kind !== "scatter" ? centre(i)
          : x0 + (x - data.xaxis.min) / (data.xaxis.max - data.xaxis.min || 1) * pw;
        return [px, along(base + value), along(base)];
      });
      const runs = [[]];                       // a gap in the data breaks the line
      for (const point of points) {
        if (point) runs.at(-1).push(point);
        else if (runs.at(-1).length) runs.push([]);
      }
      for (const run of runs) {
        if (!run.length) continue;
        const line = run.map(([x, y], i) => `${i ? "L" : "M"}${x} ${y}`).join(" ");
        if (kind === "area") {
          const back = [...run].reverse().map(([x, , base]) => `L${x} ${base}`).join(" ");
          add("path", { d: `${line} ${back} Z`, fill: item.color });
        } else if (!item.dots) {
          add("path", { d: line, fill: "none", stroke: item.color, "stroke-width": 2.25, "stroke-linejoin": "round" });
        }
        if (item.dots || item.marks || run.length === 1) {
          for (const [x, y] of run) add("circle", { cx: x, cy: y, r: 3, fill: item.color });
        }
      }
      points.forEach((point, i) => {
        if (point && item.texts?.[i]) text(point[0], point[1] - 6, item.texts[i], { "text-anchor": "middle" });
      });
    }
    return root;
  }
  const chartBox = (data, width, height, cls) => {
    const node = make("div", `of-chart-box ${cls || ""}`.trim());
    node.append(chartView(data, Math.max(80, width), Math.max(60, height)));
    return node;
  };

  // ---- Word -----------------------------------------------------------------------------------------------------
  function block(item, ctx) {
    if (item.t === "table") {
      const table = paint(make("table", "of-table"), item.css);
      if (item.align) table.style.margin = item.align === "center" ? "0 auto" : "0 0 0 auto";
      if (!item.css.width) table.style.width = `${item.cols.reduce((a, b) => a + b, 0)}pt`;
      const group = make("colgroup");
      for (const width of item.cols) {
        const col = make("col");
        col.style.width = `${width}pt`;
        group.append(col);
      }
      table.append(group);
      for (const row of item.rows) {
        const tr = make("tr");
        if (row.h) tr.style.height = `${row.h}pt`;
        if (row.before) {
          const gap = make("td", "of-gap");
          gap.colSpan = row.before;
          tr.append(gap);
        }
        for (const cell of row.cells) {
          const td = paint(make("td"), cell.css);
          if (cell.span) td.colSpan = cell.span;
          if (cell.rows) td.rowSpan = cell.rows;
          for (const inner of cell.blocks) td.append(block(inner, ctx));
          tr.append(td);
        }
        table.append(tr);
      }
      return table;
    }
    if (item.t === "box") {
      const box = make("div", "of-box");
      if (item.w) box.style.width = `${item.w}pt`;
      for (const inner of item.blocks) box.append(block(inner, ctx));
      return box;
    }
    const node = paragraph(item, ctx, "p");
    if (item.h) {
      node.setAttribute("role", "heading");
      node.setAttribute("aria-level", String(Math.min(6, item.h)));
    }
    if (item.break) node.dataset.break = "1";
    if (item.keep) node.dataset.keep = "1";
    if (item.runs.some((run) => run.page)) node.dataset.after = "1";
    if (item.tabs) stopsOf.set(node, item.tabs);
    return node;
  }
  // A tab reaches to its stop, and a centred or right stop needs the width of what follows it, so tabs are placed
  // once the paragraph is in the page. Positions are measured from the text edge, not from the paragraph indent.
  const stopsOf = new WeakMap();
  const STEP = 36 * PX;
  function layTabs(root) {
    const single = new Map();
    for (const tab of root.querySelectorAll(".of-tabstop:not(.placed)")) {
      const owner = tab.closest(".of-p");
      if (!owner) continue;
      if (!single.has(owner)) {
        const range = document.createRange();
        range.selectNodeContents(owner);
        const tallest = Math.max(1, ...[...range.getClientRects()].map((rect) => rect.height));
        single.set(owner, owner.getBoundingClientRect().height < tallest * 1.9);
      }
      const far = Math.max(0, ...(stopsOf.get(owner) || []).map((entry) => entry[0])) * PX;
      if (far > owner.clientWidth && !owner.style.marginRight) {   // Word lets such a line run into the margin
        owner.style.marginRight = `${owner.clientWidth - far}px`;
      }
      const origin = owner.getBoundingClientRect().left - parseFloat(getComputedStyle(owner).marginLeft || 0);
      const at = tab.getBoundingClientRect().left - origin;
      const stop = (stopsOf.get(owner) || []).find((entry) => entry[0] * PX > at + 0.5);
      let width = (Math.floor((at + 0.5) / STEP) + 1) * STEP - at;
      if (stop) {
        width = stop[0] * PX - at;
        if (stop[1] !== "left") {
          const range = document.createRange(), rest = [...owner.querySelectorAll(".of-tabstop")];
          const next = rest[rest.indexOf(tab) + 1];
          range.setStartAfter(tab);
          if (next) range.setEndBefore(next); else range.setEndAfter(owner.lastChild);
          const following = range.getBoundingClientRect().width;
          width -= stop[1] === "center" ? following / 2 : following;
          // The text after the stop ends exactly at it, so a rounded pixel at another zoom would wrap the line.
          if (single.get(owner)) owner.style.whiteSpace = "pre";
        }
        if (stop[2] && stop[2] !== "none") tab.classList.add("lead", `lead-${stop[2]}`);
      }
      tab.classList.add("placed");
      tab.style.width = `${Math.max(0, width)}px`;
    }
  }
  function word(host, doc, ctx, state) {
    const stage = make("div", "of-stage of-word raw");
    stage.tabIndex = 0;
    host.append(stage, zoomer(state, () => fit()));
    host.lastChild.classList.add("of-float");
    const pages = [];
    const flows = [];                          // a continuous section break keeps filling the same page
    for (const section of doc.sections) {
      if (section.page.continuous && flows.length) flows.at(-1).blocks.push(...section.blocks);
      else flows.push({ ...section, blocks: [...section.blocks] });
    }
    const sheet = (flow, first) => {
      const g = flow.page;
      const page = paint(make("div", "of-page"), doc.font);
      page.style.width = `${g.w}pt`;
      page.style.minHeight = `${g.h}pt`;
      page.style.padding = `${g.top}pt ${g.right}pt ${g.bottom}pt ${g.left}pt`;
      if (doc.background) page.style.backgroundColor = doc.background;
      for (const key of ["header", "footer"]) {
        const blocks = (first && flow[`${key}First`]) || flow[key];
        if (!blocks) continue;
        const edge = make("div", `of-${key}`);
        edge.style[key === "header" ? "top" : "bottom"] = `${g[key]}pt`;
        edge.style.left = `${g.left}pt`;
        edge.style.right = `${g.right}pt`;
        for (const item of blocks) edge.append(block(item, ctx));
        page.append(edge);
      }
      const body = make("div", "of-body");
      if (g.cols > 1) body.style.columnCount = String(g.cols);
      page.append(body);
      stage.append(page);
      pages.push(page);
      return body;
    };
    const bodies = flows.map((flow) => {
      const body = sheet(flow, true);
      body.append(...flow.blocks.map((item) => block(item, ctx)));
      return body;
    });
    if (doc.sections.at(-1).notes) {
      const notes = make("div", "of-footnotes");
      for (const note of doc.sections.at(-1).notes) {
        const row = make("div", "of-footnote");
        row.append(make("sup", null, note.mark));
        for (const item of note.blocks) row.append(block(item, ctx));
        notes.append(row);
      }
      bodies.at(-1).append(notes);
    }
    // Pages are cut where the laid-out blocks cross the page height, as a word processor does, one block at a time.
    const paginate = () => {
      for (const body of bodies) layTabs(body);
      flows.forEach((flow, index) => {
        const g = flow.page, first = bodies[index];
        const limit = (g.h - g.top - g.bottom) * PX * Math.max(1, g.cols);
        const nodes = [...first.children];
        const edges = nodes.map((node) => [node.offsetTop, node.offsetTop + node.offsetHeight]);
        let start = edges.length ? edges[0][0] : 0, body = first, count = 0, forced = false;
        nodes.forEach((node, i) => {
          const next = edges[i + 1];
          const over = edges[i][1] - start > limit
            || (node.dataset.keep && next && next[1] - start > limit && next[1] - edges[i][0] <= limit);
          if (count && (forced || node.dataset.break || over)) {
            body = sheet(flow, false);
            stage.insertBefore(pages.pop(), bodies[index + 1] ? bodies[index + 1].parentNode : null);
            start = edges[i][0];
            count = 0;
          }
          forced = Boolean(node.dataset.after);
          if (body !== first) body.append(node);
          count += 1;
        });
      });
      const all = [...stage.querySelectorAll(".of-page")];
      all.forEach((page, index) => {
        for (const field of page.querySelectorAll("[data-field]")) {
          field.textContent = String(field.dataset.field === "page" ? index + 1 : all.length);
        }
      });
      layTabs(stage);                           // headers and footers, now that their page numbers have a width
      pages.splice(0, pages.length, ...all);
    };
    let paged = false;
    const fit = () => {
      if (!paged) {
        paginate();
        paged = true;
      }
      const widest = Math.max(...flows.map((flow) => flow.page.w)) * PX;
      const scale = Math.min(1, (stage.clientWidth - 24) / widest) * (state.zoom || 1);
      for (const page of pages) page.style.zoom = String(scale);
      if (state.top) stage.scrollTop = state.top * stage.scrollHeight;
    };
    stage.addEventListener("scroll", () => { state.top = stage.scrollTop / Math.max(1, stage.scrollHeight); });
    watch(stage, ctx, fit);
  }

  // ---- Excel ----------------------------------------------------------------------------------------------------
  const letters = (index) => {
    let name = "";
    for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) name = String.fromCharCode(65 + (n - 1) % 26) + name;
    return name;
  };
  function sheetView(host, book, ctx, state) {
    const root = make("div", "of-xl");
    const bar = make("div", "of-fx");
    const nameBox = make("span", "of-name raw"), formula = make("span", "of-formula raw");
    bar.append(nameBox, make("span", "of-fx-mark raw", "fx"), formula);
    const scroll = make("div", "of-scroll");
    scroll.tabIndex = 0;
    const space = make("div", "of-space"), win = make("div", "of-window raw"), canvas = make("div", "of-canvas");
    win.append(canvas);
    space.append(win);
    scroll.append(space);
    const foot = make("div", "of-tabs");
    const tabs = make("div", "of-tablist");
    tabs.setAttribute("role", "tablist");
    book.sheets.forEach((entry, index) => {
      const tab = button("of-tab raw" + (index === book.active ? " current" : ""), entry.name, entry.name,
                         () => ctx.sheet(index));
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(index === book.active));
      if (entry.color) tab.style.boxShadow = `inset 0 -3px ${entry.color}`;
      tabs.append(tab);
    });
    foot.append(tabs, zoomer(state, () => draw(true)));
    root.append(bar, scroll, foot);
    host.append(root);
    const s = book.sheet;
    if (!s || s.chart) {
      scroll.replaceChildren(s && typeof s.chart === "object" ? chartBox(s.chart, 960, 600, "of-card")
        : frame("chart", s ? "" : undefined));
      scroll.classList.add("of-empty");
      return;
    }
    const view = state.views[book.active] ||= { sel: [0, 0], left: 0, top: 0 };
    // A chart or picture can sit far below or beside the last cell; the grid has to reach it or it is never seen.
    let lastRow = s.size[0], lastCol = s.size[1];
    for (const item of s.drawings || []) {
      const [row, col] = item.at, end = item.to;
      if (row >= 1048576 || col >= 16384) continue;
      lastRow = Math.max(lastRow, Math.min(1048576, end ? end[0] + 1
        : row + 1 + Math.ceil((item.size?.[1] ?? 160) / Math.max(1, s.height))));
      lastCol = Math.max(lastCol, Math.min(16384, end ? end[1] + 1
        : col + 1 + Math.ceil((item.size?.[0] ?? 240) / Math.max(1, s.width))));
    }
    const rowCount = Math.max(lastRow + 40, 60), colCount = Math.max(lastCol + 8, 26);
    const hidden = new Set(s.hidden || []);
    const rowsAt = new Map(s.rows.map((row) => [row.r, row]));
    const X = new Float64Array(colCount + 1), Y = new Float64Array(rowCount + 1);
    for (let c = 0; c < colCount; c += 1) X[c + 1] = X[c] + (hidden.has(c) ? 0 : s.cols[c] ?? s.width);
    const fontOf = (css = {}) => `${css.fontStyle || ""} ${css.fontWeight || ""} ${css.fontSize || book.font.fontSize} `
      + `${css.fontFamily || book.font.fontFamily}, sans-serif`;
    const joined = new Set(s.merges.map(([r, c]) => `${r},${c}`));
    const fitted = (row) => {                   // Excel grows a row to its wrapped text unless its height was set
      let height = s.height;
      for (const cell of row.c || []) {
        const style = book.styles[cell[2]] || {};
        if (!style.wrap || !cell[1] || style.rot || joined.has(`${row.r},${cell[0]}`)) continue;
        const room = Math.max(8, (s.cols[cell[0]] ?? s.width) - 6);
        ruler.font = fontOf(style.css);
        let lines = 0;
        for (const part of cell[1].split("\n")) {
          let used = 0;
          lines += 1;
          for (const word of part.split(/(?<= )/)) {
            const width = ruler.measureText(word).width;
            if (used && used + width > room) {
              lines += 1;
              used = 0;
            }
            lines += Math.floor(width / room);  // a word longer than the column breaks inside itself
            used += width % room;
          }
        }
        const size = parseFloat(style.css?.fontSize || book.font.fontSize) * PX;
        height = Math.max(height, Math.min(546, Math.round(lines * size * 1.36)));
      }
      return height;
    };
    for (let r = 0; r < rowCount; r += 1) {
      const row = rowsAt.get(r);
      Y[r + 1] = Y[r] + (row?.hide ? 0 : row?.h ?? (row ? fitted(row) : s.height));
    }
    const HW = Math.max(34, String(rowCount).length * 8 + 14), HH = 22;
    const [fr, fc] = s.freeze ? [Math.min(s.freeze[0], rowCount - 1), Math.min(s.freeze[1], colCount - 1)] : [0, 0];
    const FX = X[fc], FY = Y[fr];
    const find = (edges, value) => {            // the index whose span holds the offset
      let lo = 0, hi = edges.length - 2;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (edges[mid] <= value) lo = mid; else hi = mid - 1;
      }
      return lo;
    };
    const pane = (cls, movesX, movesY, left, top, width, height) => {
      const box = make("div", `of-pane ${cls}`), layer = make("div", "of-layer");
      box.style.cssText = `left:${left}px;top:${top}px;`
        + (width === null ? "right:0;" : `width:${width}px;`) + (height === null ? "bottom:0;" : `height:${height}px;`);
      box.append(layer);
      canvas.append(box);
      return { layer, movesX, movesY };
    };
    const panes = {
      br: pane("cells", true, true, HW + FX, HH + FY, null, null),
      tr: pane("cells", true, false, HW + FX, HH, null, FY),
      bl: pane("cells", false, true, HW, HH + FY, FX, null), tl: pane("cells", false, false, HW, HH, FX, FY),
      cs: pane("head", true, false, HW + FX, 0, null, HH), cf: pane("head", false, false, HW, 0, FX, HH),
      rs: pane("head", false, true, 0, HH + FY, HW, null), rf: pane("head", false, false, 0, HH, HW, FY),
    };
    const placed = (cls, css) => {
      const node = make("div", cls);
      node.style.cssText = css;
      canvas.append(node);
    };
    placed("of-corner", `width:${HW}px;height:${HH}px`);
    if (fc) placed("of-freeze", `left:${HW + FX - 1}px;top:0;bottom:0;width:1px`);
    if (fr) placed("of-freeze", `top:${HH + FY - 1}px;left:0;right:0;height:1px`);
    const pictures = make("div", "of-layer");
    panes.br.layer.parentNode.append(pictures);
    for (const item of s.drawings || []) {
      const [row, col, dx, dy] = item.at;
      if (row >= rowCount || col >= colCount) continue;
      const left = X[col] + dx, top = Y[row] + dy;
      const to = item.to && item.to[0] < rowCount && item.to[1] < colCount ? item.to : null;
      const width = to ? X[to[1]] + to[2] - left : item.size?.[0] ?? 240;
      const height = to ? Y[to[0]] + to[3] - top : item.size?.[1] ?? 160;
      const node = item.image ? make("img", "of-drawing")
        : item.chart ? chartBox(item.chart, width, height, "of-card") : frame(item.label, item.title);
      if (item.image) node.src = ctx.url(item.image);
      node.classList.add("of-drawing");
      node.style.cssText = `left:${left - FX}px;top:${top - FY}px;width:${Math.max(8, width)}px;`
        + `height:${Math.max(8, height)}px`;
      pictures.append(node);
    }
    const styleOf = (index) => book.styles[index] || {};
    const cellAt = (r, c) => {
      const row = rowsAt.get(r);
      if (!row || !row.c) return null;
      row.at ||= new Map(row.c.map((cell) => [cell[0], cell]));
      return row.at.get(c) || null;
    };
    const look = (r, c) => {                    // the table a cell belongs to decides its banding
      const css = {};
      for (const t of s.tables || []) {
        const [r0, c0, r1, c1] = t.ref;
        if (r < r0 || r > r1 || c < c0 || c > c1) continue;
        const body = r - r0 - (t.header ? 1 : 0);
        if (t.header && r === r0) Object.assign(css, t.head);
        else {
          if (t.base) css.backgroundColor = t.base;
          if (t.band && body % 2 === 0) css.backgroundColor = t.band;
          if (t.ink) css.color = t.ink;
          if (t.total && r === r1) css.fontWeight = "700";
        }
        if (t.line) css.borderBottom = t.line;
      }
      return css;
    };
    const fits = (text, style, width) => {
      if (text.length * 5 < width - 6) return true;
      const css = style.css || {};
      ruler.font = fontOf(css);
      return ruler.measureText(text).width <= width - 5;
    };
    const cellNode = (r, c, r2, c2, reach) => {
      const cell = cellAt(r, c), row = rowsAt.get(r);
      const style = styleOf(cell ? cell[2] : row?.s ?? s.colStyles?.[c] ?? 0);
      const node = make("div", "of-cell" + (s.grid ? " grid" : ""));
      const width = X[Math.max(c2, reach) + 1] - X[c], height = Y[r2 + 1] - Y[r];
      node.style.cssText = `left:${X[c] - 1}px;top:${Y[r] - 1}px;width:${width + 1}px;height:${height + 1}px`;
      node.dataset.r = r;
      node.dataset.c = c;
      const shown = { ...look(r, c), ...style.css };
      if (shown.backgroundColor) {              // a fill hides the gridlines around it, but not a neighbour's border
        const edge = (dr, dc, side) => styleOf(cellAt(r + dr, c + dc)?.[2] ?? -1).css?.[side];
        node.style.borderRightColor = node.style.borderBottomColor = shown.backgroundColor;
        if (!edge(0, -1, "borderRight")) node.style.borderLeftColor = shown.backgroundColor;
        if (!edge(-1, 0, "borderBottom")) node.style.borderTopColor = shown.backgroundColor;
      }
      paint(node, shown);
      if (!cell || !cell[1]) return node;
      const kind = cell[3], extra = cell[4] || {};
      let text = cell[1];
      if (kind === "n" && !fits(text, style, width)) text = "#".repeat(Math.max(1, Math.floor((width - 4) / 8)));
      const inner = make("span", "of-text", text);
      inner.style.textAlign = style.h || (kind === "n" ? "right" : kind === "s" || kind === "f" ? "" : "center");
      if (kind === "f") {
        inner.classList.add("pending");
        node.title = freehandI18n.tr("Formula without a saved result");
      }
      if (style.wrap) inner.classList.add("wrap");
      if (style.v) node.style.alignItems = style.v === "top" ? "flex-start" : "center";
      if (style.indent) inner.style.paddingInlineStart = `${style.indent * 9}px`;
      if (style.rot) inner.classList.add(`rot-${style.rot}`);
      if (extra.color) inner.style.color = extra.color;
      if (reach > c2) node.classList.add("spill");
      node.append(inner);
      return node;
    };
    let built = "", builtRange = null;
    const build = (c0, c1, r0, r1) => {
      const [selR, selC] = view.sel;
      const anchors = new Map(), covered = new Set();
      for (const [mr0, mc0, mr1, mc1] of s.merges) {
        if (mr1 < 0 || mr0 >= rowCount || mc0 >= colCount) continue;
        anchors.set(`${mr0},${mc0}`, [Math.min(mr1, rowCount - 1), Math.min(mc1, colCount - 1)]);
        if ((mr1 - mr0 + 1) * (mc1 - mc0 + 1) > 20000) continue;
        for (let r = mr0; r <= mr1; r += 1) for (let c = mc0; c <= mc1; c += 1) covered.add(`${r},${c}`);
      }
      const hiddenBy = new Set();                // empty cells under text that spilled in from a frozen column
      const fill = (p, rows, cols, carried = []) => {
        const out = [...carried], right = [], down = [];
        for (let r = rows[0]; r <= rows[1]; r += 1) {
          if (Y[r + 1] === Y[r]) continue;
          let skip = -1;
          for (let c = cols[0]; c <= cols[1]; c += 1) {
            if (X[c + 1] === X[c] || c <= skip) continue;
            const key = `${r},${c}`, merged = anchors.get(key);
            if ((covered.has(key) && !merged) || hiddenBy.has(key)) continue;
            let reach = merged ? merged[1] : c;
            const cell = cellAt(r, c);
            if (cell && cell[3] === "s" && cell[1] && !merged && !styleOf(cell[2]).wrap
                && !["center", "right"].includes(styleOf(cell[2]).h)) {
              let need = cell[1].length * 7.5 + 8 - (X[c + 1] - X[c]);   // text runs over the empty cells beside it
              const free = (at) => !cellAt(r, at)?.[1] && !covered.has(`${r},${at}`);
              while (need > 0 && reach < colCount - 1 && free(reach + 1)) {
                reach += 1;
                need -= X[reach + 1] - X[reach];
              }
              skip = reach;
            }
            const node = cellNode(r, c, merged ? merged[0] : r, merged ? merged[1] : c, reach);
            out.push(node);
            if (c < fc && reach >= fc) {
              right.push(node.cloneNode(true));
              if (!merged) for (let at = fc; at <= reach; at += 1) hiddenBy.add(`${r},${at}`);
            }
            if (merged && r < fr && merged[0] >= fr) down.push(node.cloneNode(true));
          }
        }
        const merged = anchors.get(`${selR},${selC}`) || [selR, selC];
        if (selR <= rows[1] && merged[0] >= rows[0] && selC <= cols[1] && merged[1] >= cols[0]) {
          const box = make("div", "of-select");
          box.style.cssText = `left:${X[selC] - 1}px;top:${Y[selR] - 1}px;`
            + `width:${X[merged[1] + 1] - X[selC] + 1}px;height:${Y[merged[0] + 1] - Y[selR] + 1}px`;
          out.push(box);
        }
        p.layer.replaceChildren(...out);
        return { right, down };
      };
      const heads = (p, range, edges, across, name) => {
        const out = [];
        for (let i = range[0]; i <= range[1]; i += 1) {
          if (edges[i + 1] === edges[i]) continue;
          const node = make("div", "of-head" + (i === (across ? selC : selR) ? " on" : ""), name(i));
          node.style.cssText = across ? `left:${edges[i]}px;width:${edges[i + 1] - edges[i]}px;height:${HH}px`
            : `top:${edges[i]}px;height:${edges[i + 1] - edges[i]}px;width:${HW}px`;
          out.push(node);
        }
        p.layer.replaceChildren(...out);
      };
      const frozenRows = [0, fr - 1], frozenCols = [0, fc - 1];
      const corner = fill(panes.tl, frozenRows, frozenCols);
      const side = fill(panes.bl, [r0, r1], frozenCols, corner.down);
      const top = fill(panes.tr, frozenRows, [c0, c1], corner.right);
      fill(panes.br, [r0, r1], [c0, c1], [...side.right, ...top.down]);
      heads(panes.cs, [c0, c1], X, true, letters);
      heads(panes.cf, frozenCols, X, true, letters);
      heads(panes.rs, [r0, r1], Y, false, (i) => String(i + 1));
      heads(panes.rf, frozenRows, Y, false, (i) => String(i + 1));
    };
    const describe = () => {
      const [r, c] = view.sel, cell = cellAt(r, c), extra = cell?.[4] || {};
      nameBox.textContent = `${letters(c)}${r + 1}`;
      formula.textContent = extra.f || extra.v || cell?.[1] || "";
    };
    let restored = false;
    function draw(force) {
      const z = state.zoom || 1;
      const vw = scroll.clientWidth / z, vh = scroll.clientHeight / z;
      if (!vw || !vh) return;
      space.style.width = `${(HW + X[colCount]) * z}px`;
      space.style.height = `${(HH + Y[rowCount]) * z}px`;
      win.style.width = `${scroll.clientWidth}px`;
      win.style.height = `${scroll.clientHeight}px`;
      canvas.style.zoom = String(z);
      canvas.style.width = `${vw}px`;
      canvas.style.height = `${vh}px`;
      const sx = scroll.scrollLeft / z, sy = scroll.scrollTop / z;
      if (restored) {                           // until the saved place is put back, the scroller is still at zero
        view.left = sx;
        view.top = sy;
      }
      const c0 = Math.max(fc, find(X, FX + sx)), c1 = Math.min(colCount - 1, find(X, FX + sx + vw - HW - FX));
      const r0 = Math.max(fr, find(Y, FY + sy)), r1 = Math.min(rowCount - 1, find(Y, FY + sy + vh - HH - FY));
      const inside = builtRange && c0 >= builtRange[0] && c1 <= builtRange[1] && r0 >= builtRange[2]
        && r1 <= builtRange[3];
      if (force || !inside) {
        builtRange = [Math.max(fc, c0 - 3), Math.min(colCount - 1, c1 + 3), Math.max(fr, r0 - 12),
                      Math.min(rowCount - 1, r1 + 12)];
        build(...builtRange);
        built = builtRange.join();
        root.dataset.built = built;
      }
      for (const p of Object.values(panes)) {
        p.layer.style.transform = `translate(${p.movesX ? -(FX + sx) : 0}px, ${p.movesY ? -(FY + sy) : 0}px)`;
      }
      pictures.style.transform = `translate(${-sx}px, ${-sy}px)`;
    }
    const select = (r, c, reveal) => {
      view.sel = [Math.max(0, Math.min(rowCount - 1, r)), Math.max(0, Math.min(colCount - 1, c))];
      describe();
      if (reveal) {
        const z = state.zoom || 1, [row, col] = view.sel;
        const vw = scroll.clientWidth / z - HW - FX, vh = scroll.clientHeight / z - HH - FY;
        let sx = scroll.scrollLeft / z, sy = scroll.scrollTop / z;
        if (col >= fc) sx = Math.max(X[col + 1] - FX - vw, Math.min(sx, X[col] - FX));
        if (row >= fr) sy = Math.max(Y[row + 1] - FY - vh, Math.min(sy, Y[row] - FY));
        scroll.scrollLeft = sx * z;
        scroll.scrollTop = sy * z;
      }
      draw(true);
    };
    canvas.addEventListener("click", (event) => {
      const cell = event.target.closest(".of-cell");
      if (cell) select(Number(cell.dataset.r), Number(cell.dataset.c), false);
    });
    scroll.addEventListener("keydown", (event) => {
      const step = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[event.key];
      if (!step || event.metaKey || event.ctrlKey || event.altKey) return;
      event.preventDefault();
      let [r, c] = view.sel;
      do {                                        // hidden rows and columns are stepped over
        r += step[0];
        c += step[1];
      } while (r >= 0 && c >= 0 && r < rowCount && c < colCount && (Y[r + 1] === Y[r] || X[c + 1] === X[c]));
      if (r >= 0 && c >= 0 && r < rowCount && c < colCount) select(r, c, true);
    });
    let queued = 0;
    scroll.addEventListener("scroll", () => {
      queued ||= requestAnimationFrame(() => {
        queued = 0;
        draw(false);
      });
    });
    watch(scroll, ctx, () => {
      draw(true);                                 // sizes the scrolling space, so that there is somewhere to scroll to
      if (restored) return;
      restored = true;
      scroll.scrollLeft = view.left * (state.zoom || 1);
      scroll.scrollTop = view.top * (state.zoom || 1);
      draw(true);
    });
    describe();
  }

  // ---- PowerPoint -----------------------------------------------------------------------------------------------
  const POLY = {
    triangle: "50,0 100,100 0,100", rtTriangle: "0,0 100,100 0,100", diamond: "50,0 100,50 50,100 0,50",
    parallelogram: "25,0 100,0 75,100 0,100", trapezoid: "25,0 75,0 100,100 0,100",
    pentagon: "50,0 100,38 81,100 19,100 0,38", hexagon: "25,0 75,0 100,50 75,100 25,100 0,50",
    octagon: "29,0 71,0 100,29 100,71 71,100 29,100 0,71 0,29", homePlate: "0,0 75,0 100,50 75,100 0,100",
    chevron: "0,0 75,0 100,50 75,100 0,100 25,50", rightArrow: "0,25 60,25 60,0 100,50 60,100 60,75 0,75",
    leftArrow: "100,25 40,25 40,0 0,50 40,100 40,75 100,75", upArrow: "25,100 25,40 0,40 50,0 100,40 75,40 75,100",
    downArrow: "25,0 25,60 0,60 50,100 100,60 75,60 75,0",
    star5: "50,0 61,35 98,35 68,57 79,91 50,70 21,91 32,57 2,35 39,35",
    plus: "33,0 67,0 67,33 100,33 100,67 67,67 67,100 33,100 33,67 0,67 0,33 33,33",
  };
  let markers = 0;
  function geometry(sh, ctx) {
    const fill = sh.fill || {}, line = sh.line;
    const stroke = line ? { stroke: line.color || "#000000", "stroke-width": line.w * PX,
                            "vector-effect": "non-scaling-stroke" } : { stroke: "none" };
    if (line?.dash) stroke["stroke-dasharray"] = line.dash === "dotted" ? "2 3" : "7 4";
    const plain = fill.css && !/gradient/.test(fill.css) ? fill.css : "none";
    const drawn = (child, box) => {
      const node = svg("svg", { class: "of-geom", viewBox: box, preserveAspectRatio: "none" });
      node.append(child);
      return node;
    };
    const straight = sh.geom === "line" || /Connector/.test(sh.geom);
    if (straight) {
      const node = svg("svg", { class: "of-geom of-line" });
      const path = svg("line", { x1: 0, y1: 0, x2: "100%", y2: "100%", ...stroke, fill: "none" });
      for (const [key, attr] of [["head", "marker-start"], ["tail", "marker-end"]]) {
        if (!line?.[key]) continue;
        markers += 1;
        const marker = svg("marker", { id: `of-arrow-${markers}`, viewBox: "0 0 10 10", refX: 9, refY: 5,
                                       markerWidth: 5, markerHeight: 5, orient: "auto-start-reverse" });
        marker.append(svg("path", { d: "M0,0 L10,5 L0,10 z", fill: stroke.stroke }));
        node.append(marker);
        path.setAttribute(attr, `url(#of-arrow-${markers})`);
      }
      node.append(path);
      return node;
    }
    if (sh.path) return drawn(svg("path", { d: sh.path.d, fill: plain, ...stroke }), `0 0 ${sh.path.w} ${sh.path.h}`);
    if (POLY[sh.geom] && (plain !== "none" || !fill.css)) {
      return drawn(svg("polygon", { points: POLY[sh.geom], fill: plain, ...stroke }), "0 0 100 100");
    }
    const node = make("div", "of-geom");
    if (fill.css) node.style.background = fill.css;
    if (fill.img) {
      node.style.backgroundImage = `url("${CSS.escape(ctx.url(fill.img)).replace(/\\([/:?&=.%-])/g, "$1")}")`;
      node.style.backgroundSize = "100% 100%";
    }
    if (line) node.style.border = `${line.w}pt ${line.dash || "solid"} ${line.color || "#000000"}`;
    if (POLY[sh.geom]) node.style.clipPath = `polygon(${POLY[sh.geom].replace(/(\d+),(\d+)/g, "$1% $2%")})`;
    else if (/^(ellipse|flowChartConnector|donut)$/.test(sh.geom)) node.style.borderRadius = "50%";
    else if (/ound/.test(sh.geom)) node.style.borderRadius = `${Math.min(sh.w, sh.h) * (sh.adj ?? 0.1667)}pt`;
    return node;
  }
  function slideTable(table, ctx) {
    const node = make("table", "of-grid");
    const group = make("colgroup");
    for (const width of table.cols) {
      const col = make("col");
      col.style.width = `${width}pt`;
      group.append(col);
    }
    node.append(group);
    for (const row of table.rows) {
      const tr = make("tr");
      tr.style.height = `${row.h}pt`;
      for (const cell of row.cells) {
        const td = paint(make("td"), cell.css);
        if (cell.span) td.colSpan = cell.span;
        if (cell.rows) td.rowSpan = cell.rows;
        for (const para of cell.paras || []) td.append(paragraph(para, ctx, "div"));
        tr.append(td);
      }
      node.append(tr);
    }
    return node;
  }
  function shape(sh, ctx) {
    const node = make("div", "of-shape");
    node.style.cssText = `left:${sh.x}pt;top:${sh.y}pt;width:${sh.w}pt;height:${sh.h}pt`;
    if (sh.rot) node.style.transform = `rotate(${sh.rot}deg)`;
    const flip = `${sh.flipH ? "scaleX(-1) " : ""}${sh.flipV ? "scaleY(-1)" : ""}`.trim();
    if (sh.chart) {
      node.append(chartBox(sh.chart, sh.w * PX, sh.h * PX));
    } else if (sh.frame) {
      node.append(frame(sh.frame));
    } else if (sh.table) {
      node.append(slideTable(sh.table, ctx));
    } else if (sh.img) {
      const crop = sh.crop || [0, 0, 0, 0], clip = make("div", "of-geom of-clip"), img = make("img");
      const wide = 1 - crop[0] - crop[2], tall = 1 - crop[1] - crop[3];
      img.src = ctx.url(sh.img);
      img.alt = "";
      img.decoding = "async";
      img.style.cssText = `width:${100 / wide}%;height:${100 / tall}%;left:${-crop[0] / wide * 100}%;`
        + `top:${-crop[1] / tall * 100}%`;
      if (sh.alpha !== undefined) img.style.opacity = String(sh.alpha);
      if (sh.geom === "ellipse") clip.style.borderRadius = "50%";
      else if (/ound/.test(sh.geom)) clip.style.borderRadius = `${Math.min(sh.w, sh.h) * (sh.adj ?? 0.1667)}pt`;
      if (sh.line) clip.style.border = `${sh.line.w}pt ${sh.line.dash || "solid"} ${sh.line.color || "#000000"}`;
      clip.style.transform = flip;
      clip.append(img);
      node.append(clip);
    } else {
      if (sh.fill || sh.line) {
        const drawn = geometry(sh, ctx);
        drawn.style.transform = flip;
        if (sh.shadow) drawn.style.filter = "drop-shadow(0 1.5pt 3pt rgba(0, 0, 0, .35))";
        node.append(drawn);
      }
      if (sh.text) {
        const text = make("div", `of-text-box ${sh.text.anchor}`);
        text.style.padding = [1, 2, 3, 0].map((i) => `${sh.text.inset[i]}pt`).join(" ");
        if (sh.text.nowrap) text.classList.add("nowrap");
        if (sh.text.center) text.classList.add("centered");
        if (sh.text.vert) text.classList.add(sh.text.vert === "vert270" ? "up" : "down");
        for (const para of sh.text.paras) text.append(paragraph(para, ctx, "div"));
        node.append(text);
      }
    }
    return node;
  }
  function slide(doc, item, ctx) {
    const node = make("div", "of-slide");
    node.style.width = `${doc.w}pt`;
    node.style.height = `${doc.h}pt`;
    const back = item.bg || {};
    if (back.css) node.style.background = back.css;
    if (back.img) {
      const img = make("img", "of-backdrop");
      img.src = ctx.url(back.img);
      img.alt = "";
      node.append(img);
    }
    for (const sh of item.shapes) node.append(shape(sh, ctx));
    return node;
  }
  function deck(host, doc, ctx, state) {
    const root = make("div", "of-ppt");
    root.tabIndex = 0;
    const rail = make("div", "of-rail raw"), main = make("div", "of-main");
    const stage = make("div", "of-slide-stage raw"), notes = make("div", "of-notes raw");
    const bar = make("div", "of-bar"), count = make("span", "of-count raw"), hiddenMark = make("span", "of-hidden");
    hiddenMark.textContent = "Hidden slide";
    main.append(stage, notes, bar);
    root.append(rail, main);
    host.append(root);
    if (!doc.slides.length) {
      stage.append(said(make("p", "preview-empty"), "No slides to display"));
      return;
    }
    const thumbWidth = 132, k = thumbWidth / (doc.w * PX);
    const scaled = (item, scale) => {
      const wrap = make("div", "of-scaled"), node = slide(doc, item, ctx);
      wrap.style.width = `${doc.w * PX * scale}px`;
      wrap.style.height = `${doc.h * PX * scale}px`;
      node.style.transform = `scale(${scale})`;
      wrap.append(node);
      return wrap;
    };
    const lazy = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        lazy.unobserve(entry.target);
        entry.target.querySelector(".of-thumb-face").replaceChildren(scaled(doc.slides[entry.target.dataset.i], k));
      }
    }, { root: rail, rootMargin: "300px" });
    ctx.dispose.push(() => lazy.disconnect());
    const thumbs = doc.slides.map((item, index) => {
      const thumb = button("of-thumb" + (item.hidden ? " dim" : ""), String(index + 1), undefined, () => show(index));
      const face = make("span", "of-thumb-face");
      face.style.width = `${thumbWidth}px`;
      face.style.height = `${doc.h * PX * k}px`;
      thumb.append(make("span", "of-thumb-n", String(index + 1)), face);
      thumb.dataset.i = index;
      rail.append(thumb);
      lazy.observe(thumb);
      return thumb;
    });
    let current = null;
    const fit = () => {
      if (!current) return;
      root.classList.toggle("narrow", root.clientWidth < 560);
      const scale = Math.max(0.05, Math.min((stage.clientWidth - 24) / (doc.w * PX),
                                            (stage.clientHeight - 24) / (doc.h * PX)));
      current.style.width = `${doc.w * PX * scale}px`;
      current.style.height = `${doc.h * PX * scale}px`;
      current.firstChild.style.transform = `scale(${scale})`;
    };
    function show(index) {
      state.slide = Math.max(0, Math.min(doc.slides.length - 1, index));
      const item = doc.slides[state.slide];
      current = scaled(item, 1);
      stage.replaceChildren(current);
      thumbs.forEach((thumb, i) => {
        thumb.classList.toggle("current", i === state.slide);
        thumb.setAttribute("aria-current", String(i === state.slide));
      });
      thumbs[state.slide].scrollIntoView({ block: "nearest" });
      count.textContent = `${state.slide + 1} / ${doc.count}`;
      hiddenMark.hidden = !item.hidden;
      notes.replaceChildren(...(item.notes || "").split("\n").map((line) => make("p", null, line)));
      notes.hidden = !state.notes || !item.notes?.length;
      notesButton.disabled = !item.notes?.length;
      notesButton.setAttribute("aria-pressed", String(Boolean(state.notes && item.notes?.length)));
      previous.disabled = state.slide === 0;
      next.disabled = state.slide === doc.slides.length - 1;
      fit();
    }
    const previous = button("of-step", "Previous slide", icon("back"), () => show(state.slide - 1));
    const next = button("of-step", "Next slide", icon("chev"), () => show(state.slide + 1));
    const notesButton = button("of-notes-toggle", "Notes", "Notes", () => {
      state.notes = !state.notes;
      show(state.slide);
    });
    bar.append(previous, count, next, hiddenMark, notesButton);
    root.addEventListener("keydown", (event) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const move = { ArrowRight: 1, ArrowDown: 1, PageDown: 1, " ": 1, ArrowLeft: -1, ArrowUp: -1,
                     PageUp: -1 }[event.key];
      const to = event.key === "Home" ? 0 : event.key === "End" ? doc.slides.length - 1
        : move ? state.slide + move : null;
      if (to === null) return;
      event.preventDefault();
      show(to);
    });
    show(state.slide || 0);
    watch(stage, ctx, fit);
  }

  // ctx: url(part) for a picture inside the file, sheet(index) to switch worksheets, dispose[] for observers.
  function draw(host, doc, ctx, state) {
    state.views ||= {};
    host.classList.add("of-root", `of-${doc.format}`);
    if (doc.format === "docx") word(host, doc, ctx, state);
    else if (doc.format === "xlsx") sheetView(host, doc, ctx, state);
    else deck(host, doc, ctx, state);
    const relabel = () => host.querySelectorAll("[data-said]").forEach((node) => said(node, node.dataset.said));
    addEventListener("freehand-language", relabel);
    ctx.dispose.push(() => removeEventListener("freehand-language", relabel));
    const partial = doc.partial || doc.sheet?.partial;
    if (partial) host.append(make("div", "of-partial", "Partial preview. Open the file in its app to see everything."));
  }
  return { draw };
})();
