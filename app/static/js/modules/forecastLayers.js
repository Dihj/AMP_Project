import { getMapLeft, showMapLoading, hideMapLoading } from './mapManager.js';
import { formatLegendTitle, formatLegendUnit } from './legendUtils.js';

let leftForecastOverlay = null;
let leftForecastLegendControl = null;

let leftForecastFetchController = null;

export function clearLeftForecastLayer(mapLeft) {
  if (leftForecastFetchController) {
    leftForecastFetchController.abort();
    leftForecastFetchController = null;
  }

  if (!mapLeft) return;

  if (leftForecastOverlay) {
    try { mapLeft.removeLayer(leftForecastOverlay); } catch (e) {}
    leftForecastOverlay = null;
  }

  if (leftForecastLegendControl) {
    try { mapLeft.removeControl(leftForecastLegendControl); } catch (e) {}
    leftForecastLegendControl = null;
  }
}

export function updateLeftForecastLayer(mapLeft, parameter = 'temp', day = 0) {
  if (!mapLeft || mapLeft !== getMapLeft()) return;

  if (leftForecastFetchController) {
    leftForecastFetchController.abort();
  }
  leftForecastFetchController = new AbortController();

  let url = '';
  if (parameter === 'NDVI' || parameter === 'ndvi') {
    url = `/api/ndvi/plot`;
  } else {
    const paramMap = {
      'Temp': 'temp_c',
      'temp': 'temp_c',
      'Rain': 'precipitation_surface',
      'rr': 'precipitation_surface',
      'RH': 'relative_humidity',
      'rh': 'relative_humidity',
      'Wind': 'wind_speed_10m',
      'wind': 'wind_speed_10m'
    };
    const param = paramMap[parameter] || parameter;
    url = `/api/forecast/plot?variable=${param}&day=${day}`;
  }

  showMapLoading(mapLeft, 'Chargement…', '#38bdf8');

  fetch(url, { signal: leftForecastFetchController.signal })
    .then(res => {
      if (!res.ok) throw new Error(`Server status ${res.status}`);
      return res.json();
    })
    .then(data => {
      hideMapLoading(mapLeft);
      if ((data.status && data.status !== 'success') || !data.imageUrl || !data.bounds) {
        throw new Error('Réponse cartographique invalide');
      }

      import('./uiManager.js').then(uiModule => {
        if (uiModule.state.currentNav !== 'FOR') {
          clearLeftForecastLayer(mapLeft);
          return;
        }

        clearLeftForecastLayer(mapLeft);

        if (!mapLeft.getPane('leftClimatePane')) {
          mapLeft.createPane('leftClimatePane');
          mapLeft.getPane('leftClimatePane').style.zIndex = 350;
        }

        leftForecastOverlay = L.imageOverlay(data.imageUrl, data.bounds, {
          opacity: 0.8,
          interactive: false,
          pane: 'leftClimatePane',
          className: 'amp-raster-overlay'
        });
        leftForecastOverlay.addTo(mapLeft);

        if (data.legend && Array.isArray(data.legend) && data.legend.length > 0) {
          leftForecastLegendControl = createForecastLegendControl(data, 'bottomleft');
          leftForecastLegendControl.addTo(mapLeft);
        }
      });
    })
    .catch(err => {
      if (err.name !== 'AbortError') {
        clearLeftForecastLayer(mapLeft);
        hideMapLoading(mapLeft);
        const warning = L.control({ position: 'bottomright' });
        warning.onAdd = () => {
          const el = L.DomUtil.create('div','map-legend-panel');
          el.textContent = err.message.includes('503') ? 'Données indisponibles' : 'Erreur de chargement';
          return el;
        };
        leftForecastLegendControl = warning.addTo(mapLeft);
        console.error("Left map forecast update error:", err);
      }
    });
}

function createForecastLegendControl(data, position) {
  const legendControl = L.control({ position: position });

  legendControl.onAdd = function () {
    const div = L.DomUtil.create('div', 'forecast-legend-box');
    const colors = data.legend.map(item => item.color).join(', ');
    const gradientCss = `linear-gradient(to right, ${colors})`;

    const firstVal = data.legend[0].value;
    const midVal = data.legend[Math.floor(data.legend.length / 2)].value;
    const lastVal = data.legend[data.legend.length - 1].value;
    const displayTitle = formatLegendTitle(data, 'Prévision');
    const displayUnit = formatLegendUnit(data.unit);

    div.innerHTML = `
      <div class="map-legend-panel">
        <div class="map-legend-title">${displayTitle}${displayUnit}</div>
        <div class="map-legend-gradient" style="background: ${gradientCss};"></div>
        <div class="map-legend-scale">
          <span>${firstVal}</span>
          <span>${midVal}</span>
          <span>${lastVal}</span>
        </div>
      </div>
    `;

    L.DomEvent.disableClickPropagation(div);
    return div;
  };

  return legendControl;
}
