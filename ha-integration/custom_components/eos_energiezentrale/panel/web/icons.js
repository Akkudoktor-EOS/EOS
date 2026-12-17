/* Sidebar icon: the two arrows of the Akkudoktor-EOS mark in logo.svg, without the light discs.
   HA supplies the current theme color. */
(function () {
  const path = "M21.01 106.4A45.91 45.91 0 0 0 83.19 103.26L116.17 69.59L123.32 76.56L127.84 42.25L92.87 46.87L100.03 53.85L66.04 85.68A90.56 90.56 0 0 1 51.51 96.76A56.37 56.37 0 0 1 21.01 106.4ZM106.99 21.6A45.91 45.91 0 0 0 44.81 24.74L11.83 58.41L4.68 51.44L0.16 85.75L35.13 81.13L27.97 74.15L61.96 42.32A90.56 90.56 0 0 1 76.49 31.24A56.37 56.37 0 0 1 106.99 21.6Z";
  window.customIcons = window.customIcons || {};
  window.customIcons['eos-energy'] = {
    getIcon: async name => ({path: name === 'logo' ? path : '', viewBox: '0 0 128 128'}),
    getIconList: async () => [{name: 'logo', keywords: ['EOS', 'Akkudoktor', 'energy', 'Energiezentrale']}],
  };
})();
