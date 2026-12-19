// static/js/modules/config.js

export const navConfig = {
  'MON': {
    timeType: 'months',
    timeData: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'],
    icons: [
      { name: 'Rain', iconClass: 'fa-cloud-showers-heavy' },
      { name: 'Temp', iconClass: 'fa-temperature-high' }
    ]
  },
  'FOR': {
    timeType: 'days',
    timeData: ['Jour 0', 'Jour 1', 'Jour 2', 'Jour 3'],
    leftIcons: [
      { name: 'Rain', iconClass: 'fa-cloud-showers-heavy', key: 'rr' },
      { name: 'Temp', iconClass: 'fa-temperature-high', key: 'temp' },
      { name: 'Wind', iconClass: 'fa-wind', key: 'wind' },
      { name: 'RH', iconClass: 'fa-droplet', key: 'rh' },
      { name: 'LAI', iconClass: 'fa-tree', key: 'lai' },
      { name: 'NDVI', iconClass: 'fa-leaf', key: 'NDVI' }
    ],
    rightIcons: [
      { name: 'FWI', iconClass: 'fa-fire-flame-curved', key: 'fwi' },
      { name: 'FOPI · VOD', iconClass: 'fa-triangle-exclamation', key: 'fopi' },
      ...(globalThis.document?.documentElement?.dataset.relativeFwi === '1'
        ? [{ name: 'FWI relatif', iconClass: 'fa-chart-line', key: 'relatif' }]
        : [])
    ]
  },
  'About': {
    timeType: 'none',
    timeData: [],
    icons: []
  }
};

// Use local civil time even when the browser is in another time zone.
export function defaultTime(nav, instant = new Date()) {
  if (nav !== 'MON') return navConfig[nav].timeData[0];
  const month = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Indian/Antananarivo', month: 'numeric'
  }).format(instant);
  return navConfig.MON.timeData[Number(month) - 1];
}
