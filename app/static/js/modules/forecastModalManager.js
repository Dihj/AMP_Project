import { escapeText } from './legendUtils.js';

let modalContainer = null;
let isDragging = false;
let currentX, currentY, initialX, initialY;
let xOffset = 0, yOffset = 0;

/**
 * Helper: Detects whether the page is currently in Light Mode
 */
function isLightMode() {
  return document.documentElement.classList.contains('light') || 
         document.body.classList.contains('light-mode') || 
         document.documentElement.getAttribute('data-theme') === 'light';
}

const display = (value, precision = 2) => Number.isFinite(value) ? value.toFixed(precision) : '—';
const formatScore = value => value > 0 && value < 0.001 ? '< 0,001' : display(value, 3);

// Use the selected day as the start of the forecast window. Do not bridge gaps.
function localOutlook(data, day) {
  const stats = data.statistics.fwi[day];
  const { labels } = data.scales.fwi;
  const lines = [];
  if (data.stale) return '<b>Prévision périmée · alertes suspendues</b>';
  if (stats.alert != null) {
    const scope = data.district ? 'sur au moins 10 % de la zone avec mailles voisines' : 'au point';
    const level = stats.alert;
    const tone = level >= 3 ? 'danger' : level >= 2 ? 'warning' : '';
    const text = `<b>Danger météo ${scope} · ${labels[level]}</b>`;
    lines.push(tone ? `<div class="alert-box ${tone}">${text}</div>` : text);
  } else if (data.district && Number.isFinite(stats.mean)) {
    lines.push('Aucun niveau FWI attribué à l’ensemble de la zone.');
  }
  const weather = [];
  for (const [key, label, unit] of [['tas_noon', 'température', '°C'], ['hurs_noon', 'humidité', '%'], ['wind_noon', 'vent', 'm/s'], ['rain_noon', 'pluie sur 24 h', 'mm']]) {
    const value = data[key]?.[day];
    if (Number.isFinite(value)) weather.push(`${label} ${display(value, 1)} ${unit}`);
  }
  if (weather.length) lines.push('À midi · ' + weather.join(' · '));
  for (const key of ['fwi', 'fopi']) {
    const values = data[key].slice(day);
    if (values.length < 2 || !values.every(Number.isFinite)) continue;
    const format = key === 'fwi' ? display : formatScore;
    const peak = Math.max(...values);
    const peakDay = day + values.indexOf(peak);
    const next = values[1];
    const trend = format(next) === format(values[0]) ? 'stable' : next > values[0] ? 'en hausse' : 'en baisse';
    const name = key.toUpperCase() + (data.district ? ' moyen' : '');
    let line = `${name} ${trend} le ${data.dates[day+1]} (${format(next)})`;
    if (peakDay > day+1 && format(peak) !== format(next)) line += ` · maximum prévu le ${data.dates[peakDay]} (${format(peak)})`;
    lines.push(line);
  }
  return lines.join('<br>');
}

function renderDay(data, day) {
  const details = [];
  for (const key of ['fwi', 'fopi']) {
    const value = data[key][day];
    const container = document.getElementById(key + '-gauge-container');
    const { levels, labels, colors } = data.scales[key];
    const stats = data.statistics[key][day];
    const title = key === 'fwi' ? 'FWI' : 'FOPI · VOD';
    Plotly.purge(container);
    container.textContent = '';
    if (Number.isFinite(value)) {
      const level = levels.filter(min => min <= value).length - 1;
      const max = key === 'fwi' ? Math.max(80, Math.ceil(value / 10) * 10) : 1;
      const previous = data[key][day - 1];
      Plotly.newPlot(container, [{
        type: 'indicator', value,
        mode: Number.isFinite(previous) ? 'gauge+number+delta' : 'gauge+number',
        delta: { reference: previous ?? value, increasing: {color: "#ef4444"}, decreasing: {color: "#22c55e"} },
        number: { valueformat: key === 'fwi' ? '.2f' : (value > 0 && value < 0.001 ? '.2e' : '.3f') },
        title: { text: title + ' · ' + labels[level], font: { size: 14 } },
        gauge: {
          axis: { range: [0, max] },
          bar: { color: colors[level] },
          steps: levels.map((v, i) => ({ range: [v, levels[i + 1] ?? max], color: colors[i] + '55' }))
        }
      }], {
        height: 195, width: Math.min(330, container.clientWidth || 330),
        margin: { t: 55, r: 35, l: 35, b: 20 }, paper_bgcolor: 'transparent',
        font: { color: isLightMode() ? '#0f172a' : '#fff' }
      }, { displayModeBar: false, responsive: true });
    } else {
      container.textContent = title + (key === 'fopi' && data.quality.vod_status !== 'available'
        ? ' · VOD indisponible' : ' · données indisponibles');
    }
    if (data.district && Number.isFinite(stats.mean)) {
      const metric = key === 'fopi' ? formatScore : display;
      details.push(`<b>${title}</b> · moyenne ${metric(stats.mean)} · max ${metric(stats.maximum)} · P90 ${metric(stats.p90)} · P95 ${metric(stats.p95)} · couverture ${display(stats.coverage_pct, 1)} %`);
      details.push(stats.categories.filter(c => c.km2 > 0).map(c =>
        `${labels[c.level]} ${display(c.pct, 1)} % (${display(c.km2, 0)} km²)`).join(' · '));
    }
  }
  const outlook = localOutlook(data, day);
  if (data.vod_coastal_cells > 0) {
    details.push(data.district
      ? `VOD estimée sur le littoral · ${data.vod_coastal_cells} maille(s)`
      : 'VOD estimée à partir des mailles terrestres voisines du littoral');
  }
  if (outlook) details.unshift(`<div class="advisory-title">Situation du ${data.dates[day]}</div>${outlook}`);
  if (data.statistics.relatif) {
    const parts = data.statistics.relatif[day].categories.filter(c => c.km2 > 0).map(c =>
      data.scales.relatif.labels[c.level] + (data.district ? ' (' + display(c.pct, 1) + ' %)' : ''));
    if (parts.length) details.push('FWI relatif · ' + escapeText(data.quality.reference) + ' · ' + parts.join(' · '));
  }
  const panel = document.getElementById('fire-details');
  panel.hidden = !details.length;
  panel.innerHTML = details.join('<br>');
}

function downloadSummaryAsPNG(locationName) {
  const modalElem = document.getElementById('forecast-summary-modal');
  if (!modalElem) return;

  const downloadBtn = document.getElementById('download-forecast-modal-btn');
  const originalBtnContent = downloadBtn ? downloadBtn.innerHTML : '';

  if (downloadBtn) {
    downloadBtn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i>';
    downloadBtn.disabled = true;
  }

  const table = modalElem.querySelector('.forecast-table-scroll');
  const origWidth = modalElem.style.minWidth;
  if (table) modalElem.style.minWidth = Math.max(720,table.scrollWidth + 60) + 'px';
  const origMaxHeight = modalElem.style.maxHeight;
  const origOverflow = modalElem.style.overflowY;
  modalElem.style.maxHeight = 'none';
  modalElem.style.overflowY = 'visible';

  if (typeof html2canvas === 'undefined') {
    modalElem.style.minWidth = origWidth;
    modalElem.style.maxHeight = origMaxHeight;
    modalElem.style.overflowY = origOverflow;
    alert('Export indisponible.');
    if (downloadBtn) {
      downloadBtn.innerHTML = originalBtnContent;
      downloadBtn.disabled = false;
    }
    return;
  }

  const canvasBgColor = isLightMode() ? '#ffffff' : '#0f172a';

  html2canvas(modalElem, {
    backgroundColor: canvasBgColor,
    useCORS: true,
    scale: 2,
    logging: false
  }).then(canvas => {
    modalElem.style.minWidth = origWidth;
    modalElem.style.maxHeight = origMaxHeight;
    modalElem.style.overflowY = origOverflow;

    if (downloadBtn) {
      downloadBtn.innerHTML = originalBtnContent;
      downloadBtn.disabled = false;
    }

    const link = document.createElement('a');
    const sanitizedName = (locationName || 'summary').replace(/[^a-z0-9]/gi, '_').toLowerCase();
    const timeStamp = new Date().toISOString().slice(0, 10);
    
    link.download = `resume_meteo_feu_${sanitizedName}_${timeStamp}.png`;
    link.href = canvas.toDataURL('image/png');
    link.click();
  }).catch(err => {
    console.error('[Export Error] Failed to export PNG:', err);
    modalElem.style.minWidth = origWidth;
    modalElem.style.maxHeight = origMaxHeight;
    modalElem.style.overflowY = origOverflow;
    if (downloadBtn) {
      downloadBtn.innerHTML = originalBtnContent;
      downloadBtn.disabled = false;
    }
  });
}

function makeDraggable(modal, handle) {
  handle.style.cursor = 'move';
  handle.addEventListener('mousedown', dragStart);
  document.addEventListener('mouseup', dragEnd);
  document.addEventListener('mousemove', drag);

  function dragStart(e) {
    if (window.matchMedia('(max-width: 700px)').matches) return;
    if (e.target.closest('.forecast-modal-btn-action') || e.target.closest('.day-tab-btn')) return;
    initialX = e.clientX - xOffset;
    initialY = e.clientY - yOffset;
    if (e.target === handle || handle.contains(e.target)) {
      isDragging = true;
    }
  }

  function dragEnd() {
    initialX = currentX;
    initialY = currentY;
    isDragging = false;
  }

  function drag(e) {
    if (isDragging) {
      e.preventDefault();
      currentX = e.clientX - initialX;
      currentY = e.clientY - initialY;
      xOffset = currentX;
      yOffset = currentY;
      modal.style.transform = `translate(calc(-50% + ${currentX}px), calc(-50% + ${currentY}px))`;
    }
  }
}

function getOrCreateModal() {
  if (modalContainer) return modalContainer;

  modalContainer = document.createElement('div');
  modalContainer.id = 'forecast-summary-modal';
  modalContainer.className = 'forecast-modal hidden';

  // CSS structure using CSS variables
  const style = document.createElement('style');
  style.textContent = `
    :root {
      --modal-bg: #0f172a;
      --modal-border: rgba(255, 255, 255, 0.15);
      --modal-text: #f8fafc;
      --modal-subtext: #94a3b8;
      --modal-card-bg: rgba(30, 41, 59, 0.7);
      --modal-card-border: rgba(255, 255, 255, 0.08);
      --modal-table-header: #1e293b;
      --modal-table-row: #e2e8f0;
      --modal-tab-bg: #1e293b;
    }

    html.light, body.light-mode, [data-theme="light"] {
      --modal-bg: #ffffff;
      --modal-border: #e2e8f0;
      --modal-text: #0f172a;
      --modal-subtext: #64748b;
      --modal-card-bg: #f8fafc;
      --modal-card-border: #e2e8f0;
      --modal-table-header: #f1f5f9;
      --modal-table-row: #334155;
      --modal-tab-bg: #f1f5f9;
    }

    .forecast-modal {
      position: fixed;
      top: 50%;
      left: 50%;
      transform: translate(-50%, -50%);
      width: 780px;
      max-width: 92vw;
      max-height: 85vh;
      overflow-y: auto;
      background: var(--modal-bg);
      border: 1px solid var(--modal-border);
      border-radius: 12px;
      box-shadow: 0 20px 25px -5px rgba(0, 0, 0, 0.3);
      z-index: 2000;
      color: var(--modal-text);
      font-family: system-ui, -apple-system, sans-serif;
      padding: 18px 22px;
      user-select: none;
    }
    .forecast-modal::-webkit-scrollbar { width: 6px; }
    .forecast-modal::-webkit-scrollbar-track { background: transparent; }
    .forecast-modal::-webkit-scrollbar-thumb { background: rgba(100, 116, 139, 0.5); border-radius: 4px; }
    .forecast-modal.hidden { display: none !important; }
    .forecast-modal-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid var(--modal-border);
      padding-bottom: 10px;
      margin-bottom: 12px;
      cursor: move;
    }
    .forecast-modal-title { font-size: 15px; font-weight: 700; color: #0284c7; }
    .modal-actions { display: flex; align-items: center; gap: 8px; }
    .forecast-modal-btn-action {
      background: transparent;
      border: 1px solid var(--modal-border);
      color: var(--modal-subtext);
      font-size: 14px;
      cursor: pointer;
      padding: 4px 8px;
      border-radius: 6px;
      transition: all 0.2s;
    }
    .forecast-modal-btn-action:hover {
      color: #0284c7;
      border-color: #0284c7;
      background: rgba(56, 189, 248, 0.1);
    }
    .gauges-wrapper {
      display: flex;
      justify-content: space-around;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      background: var(--modal-card-bg);
      border: 1px solid var(--modal-card-border);
      border-radius: 10px;
      padding: 10px 0;
      margin-bottom: 14px;
    }
    #fwi-gauge-container,
    #fopi-gauge-container {
      width: 330px;
      max-width: 100%;
      min-height: 190px;
      flex: 1 1 320px;
    }
    .day-tabs { display: flex; gap: 8px; justify-content: center; margin-bottom: 10px; }
    .day-tab-btn {
      background: var(--modal-tab-bg);
      border: 1px solid var(--modal-border);
      color: var(--modal-subtext);
      padding: 5px 16px;
      border-radius: 6px;
      cursor: pointer;
      font-size: 12px;
      font-weight: 600;
      transition: all 0.2s;
    }
    .day-tab-btn.active { background: #0284c7; color: #ffffff; border-color: #38bdf8; }
    .forecast-metrics-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 14px; }
    .forecast-card {
      background: var(--modal-card-bg);
      border: 1px solid var(--modal-card-border);
      border-radius: 8px;
      padding: 10px 12px;
    }
    .forecast-card-label { font-size: 11px; text-transform: uppercase; color: var(--modal-subtext); margin-bottom: 4px; }
    .forecast-card-value { font-size: 12px; font-weight: 600; }
    .forecast-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
      text-align: center;
      background: var(--modal-card-bg);
      border-radius: 8px;
      overflow: hidden;
      border: 1px solid var(--modal-card-border);
      margin-bottom: 16px;
    }
    .forecast-table-scroll {
      width: 100%;
      overflow-x: auto;
      margin-bottom: 16px;
    }
    .forecast-table-scroll .forecast-table {
      margin-bottom: 0;
    }
    .forecast-table th { background: var(--modal-table-header); color: var(--modal-text); padding: 8px 10px; font-weight: 600; }
    .forecast-table td { padding: 8px 10px; border-bottom: 1px solid var(--modal-card-border); color: var(--modal-table-row); }
    .forecast-table td:first-child { text-align: left; font-weight: 600; color: var(--modal-subtext); }
    .advisory-section {
      background: var(--modal-card-bg);
      border: 1px solid var(--modal-card-border);
      border-radius: 8px;
      padding: 12px 14px;
      margin: 10px 0;
      line-height: 1.55;
    }
    .advisory-title { font-size: 13px; font-weight: 700; color: var(--modal-text); margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }
    .alert-box { border-radius: 6px; padding: 10px 12px; margin-bottom: 10px; font-size: 12px; display: flex; gap: 10px; align-items: flex-start; }
    .alert-box.danger { background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.4); color: #ef4444; }
    .alert-box.warning { background: rgba(245, 158, 11, 0.15); border: 1px solid rgba(245, 158, 11, 0.4); color: #d97706; }
    .advisory-list { margin: 0; padding-left: 18px; font-size: 12px; color: var(--modal-subtext); }
    .advisory-list li { margin-bottom: 6px; }
    @media (max-width: 700px) {
      .forecast-modal {
        top: 8px;
        left: 8px;
        width: calc(100vw - 16px);
        max-width: none;
        max-height: calc(100vh - 16px);
        transform: none !important;
        padding: 12px;
        border-radius: 10px;
      }
      .forecast-modal-header {
        align-items: flex-start;
        gap: 10px;
        cursor: default;
      }
      .forecast-modal-title {
        display: flex;
        align-items: center;
        gap: 6px;
        min-width: 0;
        font-size: 13px;
        line-height: 1.25;
      }
      .forecast-modal-title span {
        white-space: normal;
      }
      .modal-actions {
        flex: 0 0 auto;
      }
      .day-tabs {
        justify-content: flex-start;
        overflow-x: auto;
        padding-bottom: 2px;
      }
      .day-tab-btn {
        flex: 0 0 auto;
        padding: 5px 10px;
        font-size: 11px;
      }
      .gauges-wrapper {
        flex-direction: column;
        align-items: stretch;
        padding: 8px;
      }
      #fwi-gauge-container,
      #fopi-gauge-container {
        width: 100%;
        flex-basis: auto;
      }
      .forecast-metrics-grid {
        grid-template-columns: 1fr;
      }
      .forecast-table {
        min-width: 560px;
      }
      .advisory-title {
        align-items: flex-start;
        font-size: 12px;
        line-height: 1.25;
      }
      .alert-box {
        font-size: 11px;
      }
    }
  `;
  document.head.appendChild(style);
  document.body.appendChild(modalContainer);

  return modalContainer;
}



export function renderForecastSummaryModal(data, meta = {}) {
  const modal = getOrCreateModal();
  const nameLabel = meta.name || 'Zone sélectionnée';
  const info = data.fire_info;
  let observed = 'Détections FIRMS indisponibles';
  if (info.active_count != null) {
    const area = data.district ? 'dans la zone' : 'dans un rayon de 50 km';
    const cell = Number.isInteger(info.cell_count) ? ` · ${info.cell_count} dans la maille sélectionnée` : '';
    observed = `<b>MODIS · dernières 24 h</b><br>${info.active_count} détection(s) ${area}${cell}`;
    if (info.latest_acquisition_utc) {
      observed += `<br>Dernière détection ${area} · ${info.latest_acquisition_utc.slice(0, 16).replace('T', ' ')} UTC`;
    }
    observed += `<br>Relevé FIRMS · ${info.fetched_utc.slice(0, 16).replace('T', ' ')} UTC`;
    if (info.active_count > 0 && !data.district && Number.isFinite(info.min_distance_km)) {
      observed += `<br>Détection la plus proche à ${display(info.min_distance_km, 2)} km`;
    }
    if (info.cell_count > 0 || (data.district && info.active_count > 0)) {
      observed = '<b>Détection dans la sélection · à vérifier sur le terrain</b><br>' + observed;
    }
  }
  const rows = [
    ['Température max. (°C)', 'temperature'], ['Humidité min. (%)', 'rh'],
    ['Vent moyen (m/s)', 'wind'], ['Pluie civile (mm)', 'rainfall'],
    ['Pluie sur 24 h à midi (mm)', 'rain_noon'], ['FWI', 'fwi'], ['FOPI · VOD', 'fopi']
  ];
  const vegetation = [];
  if (Number.isFinite(data.vod)) {
    vegetation.push(`VOD · ${display(data.vod, 3)} · fin de période ${escapeText(data.quality.vod_end_utc)}`);
  }
  if (Number.isFinite(data.lai)) {
    vegetation.push(`<b>Indice foliaire (LAI) · ${display(data.lai)} m²/m²</b>`);
    const periods = data.lai_periods || [];
    const ends = [...new Set(periods.map(p => p.end))].sort();
    const source = periods.length === 1 ? periods[0].source : data.quality.lai_source;
    const period = ends.length > 1 ? `du ${ends[0]} au ${ends.at(-1)}` : (ends[0] || data.quality.lai_end);
    vegetation.push(`${escapeText(source)} · ${ends.length > 1 ? 'fins de période' : 'fin de période'} ${escapeText(period)}`);
    if (data.lai_composite_cells) {
      vegetation.push(data.district ? `${data.lai_composite_cells} maille(s) avec plusieurs composites LAI` : 'LAI issu de plusieurs composites');
    }
  }
  if (Number.isFinite(data.lai_coverage_pct)) vegetation.push(`Couverture LAI · ${display(data.lai_coverage_pct,1)} %`);
  if (Number.isFinite(data.ndvi_trend)) {
    const trend = data.ndvi_trend > 0 ? 'en hausse' : data.ndvi_trend < 0 ? 'en baisse' : 'stable';
    vegetation.push(`NDVI ${trend} (${display(data.ndvi_trend, 4)}) · ${escapeText(data.quality.ndvi_end)}`);
  }
  if (Number.isFinite(data.ndvi_coverage_pct)) vegetation.push(`Couverture NDVI · ${display(data.ndvi_coverage_pct,1)} %`);
  modal.innerHTML = `
    <div class="forecast-modal-header" id="forecast-modal-header">
      <div class="forecast-modal-title">Prévisions météo et risque de feu</div>
      <div class="modal-actions">
        <button class="forecast-modal-btn-action" id="download-forecast-modal-btn" title="Télécharger le résumé (PNG)"><i class="fa-solid fa-download"></i></button>
        <button class="forecast-modal-btn-action" id="close-forecast-modal-btn" title="Fermer"><i class="fa-solid fa-xmark"></i></button>
      </div>
    </div>
    <b id="forecast-location"></b> ${data.district ? ' · moyennes de zone' : ''}<br>
    AIFS · initialisation ${escapeText(data.quality.aifs_init_time)} UTC · état du ${escapeText(data.quality.fire_state_signature)}
    <div class="day-tabs">${data.dates.map((date,i) => `<button class="day-tab-btn" data-day="${i}">${date}</button>`).join('')}</div>
    <div class="gauges-wrapper"><div id="fwi-gauge-container"></div><div id="fopi-gauge-container"></div></div>
    <div class="advisory-section" id="fire-details"></div>
    <div class="forecast-metrics-grid">
      ${vegetation.length ? `<div class="forecast-card">${vegetation.join('<br>')}</div>` : ''}
      <div class="forecast-card" style="${info.active_count > 0 ? 'border-left:4px solid #ef4444' : ''}">${observed}</div>
    </div>
    <div class="forecast-table-scroll">
      <table class="forecast-table">
        <thead><tr><th>Paramètre</th>${data.dates.map(d => '<th>'+d+'</th>').join('')}</tr></thead>
        <tbody>${rows.map(([label,key]) => `<tr><td>${label}</td>${data[key].map(v =>
          '<td>'+(key === 'fopi' ? formatScore(v) : display(v))+'</td>').join('')}</tr>`).join('')}</tbody>
      </table>
    </div>
    <p>Aide à la décision AMP · <a href="https://www.meteomadagascar.mg/vigilance/" target="_blank" rel="noopener" style="color: #0ea5e9">Vigilance officielle de la DGM</a></p>`;
  modal.querySelector('#forecast-location').textContent = nameLabel;
  modal.classList.remove('hidden');
  const tabs = modal.querySelectorAll('.day-tab-btn');
  tabs.forEach((btn, i) => {
    btn.onclick = () => {
      tabs.forEach(b => b.classList.toggle('active', b === btn));
      renderDay(data, i);
    };
  });
  tabs[meta.day ?? 0]?.click();
  modal.querySelector('#download-forecast-modal-btn').onclick = () => downloadSummaryAsPNG(nameLabel);
  makeDraggable(modal, modal.querySelector('#forecast-modal-header'));
  modal.querySelector('#close-forecast-modal-btn').onclick = () => modal.classList.add('hidden');
}
