import { getMapRight, showMapLoading, hideMapLoading } from './mapManager.js';
import { formatLegendTitle, formatLegendUnit } from './legendUtils.js';

let rightFireIndexOverlay = null;
let rightFireIndexLegendControl = null;
let fireIndexFetchController = null;

/**
 * Displays the selected fire index in the right map.
 * @param {L.Map} mapRight - Leaflet map handle for the right container
 * @param {string} indexType - 'fwi', 'fopi' or 'relatif'
 * @param {number} dayNum - Zero-based forecast day
 */

export function updateRightFireIndexLayer(mapRight, indexType = 'fwi', dayNum = 0) {
  if (!mapRight || mapRight !== getMapRight()) return;

  if (fireIndexFetchController) {
    fireIndexFetchController.abort();
  }
  fireIndexFetchController = new AbortController();

  showMapLoading(mapRight, `Chargement ${indexType.toUpperCase()} (jour ${dayNum})...`, '#f43f5e');

  const url = `/api/fire-indices/plot?index=${encodeURIComponent(indexType)}&day=${dayNum}`;

  fetch(url, { signal: fireIndexFetchController.signal })
    .then((res) => {
      if (!res.ok) throw new Error(`Server status ${res.status}`);
      return res.json();
    })
    .then((data) => {

      hideMapLoading(mapRight);

      if (data.status !== 'success' || !data.imageUrl || !data.bounds) {
        throw new Error('Invalid fire index response');
      }

      const matches = data.index === indexType && data.method === 'cffdrs-r-4d20a303-lat-09Z-v3';
      const validScore = indexType !== 'fopi' || (
        data.fopi_method === 'DiGiuseppe2023-VOD-BA-b430e1f19d1d' && data.vod_status === 'available'
      );
      if (!matches || !validScore || data.day_index !== dayNum) {
        throw new Error('Incompatible fire index response');
      }

      clearRightFireIndexLayer(mapRight);

      rightFireIndexOverlay = L.imageOverlay(data.imageUrl, data.bounds, {
        opacity: indexType === 'fopi' ? 0.97 : 0.8,
        interactive: false,
        zIndex: 400,
        className: 'amp-raster-overlay'
      }).addTo(mapRight);

      if (data.legend && Array.isArray(data.legend) && data.legend.length > 0) {
        rightFireIndexLegendControl = createFireIndexLegendControl(data, 'bottomright');
        rightFireIndexLegendControl.addTo(mapRight);
      }
    })
    .catch((err) => {

      if (err.name !== 'AbortError') {
        clearRightFireIndexLayer(mapRight);
        hideMapLoading(mapRight);
        const warning = L.control({ position: 'bottomright' });
        warning.onAdd = () => {
          const el = L.DomUtil.create('div','map-legend-panel');
          if (err.message === 'Incompatible fire index response') {
            el.textContent = 'Version du serveur incompatible · indice masqué';
          } else if (err.message.includes('503')) {
            el.textContent = indexType === 'relatif' ? 'FWI relatif indisponible' : indexType === 'fopi' ? 'FOPI indisponible · VOD absente ou non validée' : 'FWI indisponible';
          } else {
            el.textContent = 'Erreur de chargement';
          }
          return el;
        };
        rightFireIndexLegendControl = warning.addTo(mapRight);
        console.error('Failed to load Fire Index layer:', err);
      }

    });
}

export function clearRightFireIndexLayer(mapRight) {
  if (fireIndexFetchController) {
    fireIndexFetchController.abort();
    fireIndexFetchController = null;
  }

  if (!mapRight) return;

  if (rightFireIndexOverlay) {
    try { mapRight.removeLayer(rightFireIndexOverlay); } catch (e) {}
    rightFireIndexOverlay = null;
  }

  if (rightFireIndexLegendControl) {
    try { mapRight.removeControl(rightFireIndexLegendControl); } catch (e) {}
    rightFireIndexLegendControl = null;
  }
}

function createFireIndexLegendControl(data, position = 'bottomright') {
  const legendControl = L.control({ position: position });

  legendControl.onAdd = function () {
    const div = L.DomUtil.create('div', 'fire-index-legend-box');

    const displayTitle = formatLegendTitle(data, 'Indices de risque de feu');
    const displayUnit = formatLegendUnit(data.unit);

    const rowsHtml = data.legend.map((item) => `
      <div class="map-legend-row">
        <span class="map-legend-swatch" style="background: ${item.color};"></span>
        <span>${item.value}</span>
      </div>
    `).join('');

    div.innerHTML = `
      <div class="map-legend-panel" style="--map-legend-accent: #f43f5e;">
        <div class="map-legend-title">${displayTitle}${displayUnit}</div>
        ${rowsHtml}
        ${data.index === 'fopi' && data.vod_coastal_cells > 0 ? '<small>VOD estimée sur une partie du littoral</small><br>' : ''}
        <small>${data.title.startsWith('FOPI') ? 'Transparent · hors zone' : 'Transparent · hors zone ou sans données'}</small>
      </div>
    `;

    L.DomEvent.disableClickPropagation(div);
    return div;
  };

  return legendControl;
}
