// Compatibility for older imports. Use the same scales, nulls and summaries.
import { renderForecastSummaryModal } from './forecastModalManager.js';

export function renderForecastSummaryChart(containerId, data, meta = {}) {
  return renderForecastSummaryModal(data, meta);
}
