/* Each fragment inherits the diagram's stroke and colour in a 24 × 24 viewBox. */
const additionalDiagramStencils = {
  groups: [
    ["Endpoint devices", ["laptop", "mobile", "endpoint", "printer", "sensor"]],
    ["Network connectivity", ["access-point", "vpn", "load-balancer", "proxy", "internet", "subnet", "dns"]],
    ["Services & workloads", ["virtual-machine", "container", "application", "process", "mail", "repository"]],
    ["Identity & evidence", ["attacker", "identity", "certificate", "file", "log", "alert", "disk"]],
  ],
  stencils: {
    laptop: ["Laptop", "blue",
      '<rect x="5" y="3.5" width="14" height="12" rx="1.5"/>' +
      '<path d="m5 15.5-3 4a1 1 0 0 0 1 1h18a1 1 0 0 0 1-1l-3-4m-9 2.5h4"/>'],
    mobile: ["Mobile", "blue",
      '<rect x="7" y="2.5" width="10" height="19" rx="2.3"/>' +
      '<path d="M10.5 5h3m-2.5 13.5h2"/>'],
    endpoint: ["Endpoint", "blue",
      '<path d="M12 15.5H4A1.5 1.5 0 0 1 2.5 14V5A1.5 1.5 0 0 1 4 3.5h14A1.5 1.5 0 0 1 19.5 5v2.5M9 15.5v4m-3 0h6"/>' +
      '<path d="m17.5 9.5 4 1.6v3.2c0 2.6-1.6 4.6-4 5.9-2.4-1.3-4-3.3-4-5.9v-3.2z"/>'],
    printer: ["Printer", "slate",
      '<path d="M6.5 8V3h11v5M6.5 17H4a1.5 1.5 0 0 1-1.5-1.5v-6A1.5 1.5 0 0 1 4 8h16a1.5 1.5 0 0 1 1.5 1.5v6A1.5 1.5 0 0 1 20 17h-2.5"/>' +
      '<path d="M6.5 14.5h11V21h-11zM17.5 11h.5"/>'],
    sensor: ["Sensor", "cyan",
      '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5.5"/>' +
      '<path d="m12 12 6.4-6.4"/><circle cx="9.5" cy="14" r=".9" fill="currentColor" stroke="none"/>'],

    "access-point": ["Access point", "cyan",
      '<path d="M3 7.5q9-8.5 18 0m-14.5 3q5.5-5.3 11 0m-7.5 2.8q2-2 4 0"/>' +
      '<rect x="4" y="16" width="16" height="5" rx="1.7"/><path d="M15.5 18.5h1.7"/>'],
    vpn: ["VPN", "green",
      '<path d="m12 2.5 8 3v5.7c0 4.6-3.3 8-8 10.3-4.7-2.3-8-5.7-8-10.3V5.5z"/>' +
      '<rect x="8.7" y="10.6" width="6.6" height="5.1" rx="1"/><path d="M10 10.5V9a2 2 0 0 1 4 0v1.5"/>'],
    "load-balancer": ["Load balancer", "cyan",
      '<path d="M2.5 12h18M8.5 12V5h12m-12 7v7h12"/>' +
      '<path d="m18 2.7 2.5 2.3-2.5 2.3m0 2.4 2.5 2.3-2.5 2.3m0 2.4 2.5 2.3-2.5 2.3"/>'],
    proxy: ["Proxy", "cyan",
      '<path d="M12 2.5v2.7m0 5.1v3.4m0 5.1v2.7M2.5 7.8h18.7m-3-3 3 3-3 3M21.5 16.2H2.8m3-3-3 3 3 3"/>'],
    internet: ["Internet", "blue",
      '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/>' +
      '<path d="M3 12h18"/>'],
    subnet: ["Subnet", "cyan",
      '<rect x="2.5" y="4" width="19" height="16" rx="2.5" stroke-dasharray="3 2.5"/>' +
      '<path d="M6.5 8.5h11m-10 0v4m4.5-4v4m4.5-4v4"/>' +
      '<circle cx="7.5" cy="14" r="1.5"/><circle cx="12" cy="14" r="1.5"/><circle cx="16.5" cy="14" r="1.5"/>'],
    dns: ["DNS", "cyan",
      '<circle cx="9" cy="9" r="6.3"/><ellipse cx="9" cy="9" rx="2.6" ry="6.3"/><path d="M3 9h12"/>' +
      '<circle cx="16.4" cy="15.8" r="3.3"/><path d="m18.7 18.2 3 3"/>'],

    "virtual-machine": ["Virtual machine", "purple",
      '<rect x="2.5" y="3" width="15" height="13" rx="1.6"/>' +
      '<path d="M7 20h12a2 2 0 0 0 2-2V7M6 7.4l2.2 2.1L6 11.6m5 0h3"/>'],
    container: ["Container", "purple",
      '<path d="m3 7 5-3h13v13l-5 3H3zM3 7h13v13m0-13 5-3M6.5 10v7m3-7v7m3-7v7"/>'],
    application: ["Application", "blue",
      '<rect x="2.5" y="3.5" width="19" height="17" rx="2"/>' +
      '<path d="M3 8.5h18M8.5 8.5V20m3.5-8h6m-6 4h3.5"/>' +
      '<circle cx="6" cy="6" r=".7" fill="currentColor" stroke="none"/>'],
    process: ["Process", "purple",
      '<rect x="5.5" y="5.5" width="13" height="13" rx="2"/>' +
      '<path d="M9 2.5v3m6-3v3m-6 13v3m6-3v3M2.5 9h3m-3 6h3m13-6h3m-3 6h3M8 12h2l1.5-3.2 2 6.4L15 12h1"/>'],
    mail: ["Mail", "blue",
      '<rect x="2.5" y="4.5" width="19" height="15" rx="2"/>' +
      '<path d="m3.5 6 8.5 7 8.5-7m-17 12 5.1-4.6M20.5 18l-5.1-4.6"/>'],
    repository: ["Repository", "purple",
      '<circle cx="6.5" cy="4.8" r="2.3"/><circle cx="6.5" cy="19.2" r="2.3"/><circle cx="17.5" cy="7" r="2.3"/>' +
      '<path d="M6.5 7.1v9.8m0-1c0-5.8 11-2.5 11-6.6"/>'],

    attacker: ["Attacker", "red",
      '<circle cx="12" cy="7" r="3.5"/><path d="M4 21v-2a8 8 0 0 1 11-7.4"/>' +
      '<circle cx="18" cy="17" r="3.5"/><path d="M18 15v2.5m0 1.5h.01"/>'],
    identity: ["Identity", "green",
      '<rect x="2.5" y="5" width="19" height="14" rx="2"/>' +
      '<circle cx="8" cy="10" r="2"/><path d="M4.8 16c.8-3.5 5.6-3.5 6.4 0m2.8-6.2h4.2M14 14h3"/>'],
    certificate: ["Certificate", "green",
      '<path d="M11 20H4V3h15v6M7.5 7h8m-8 4h3.5"/>' +
      '<circle cx="16.8" cy="13.8" r="3.3"/><path d="m14.7 16.4-1.2 5 3.3-1.6 3.4 1.6-1.3-5"/>'],
    file: ["File", "slate",
      '<path d="M7 5h8l5 5v11H7zM15 5v5h5M4 17.5v-15h8"/>'],
    log: ["Log", "slate",
      '<rect x="5" y="3" width="15" height="18" rx="1.5"/>' +
      '<path d="M2.5 7h4.2m-4.2 5h4.2m-4.2 5h4.2M10.5 7.5h6m-6 4.5h6m-6 4.5h4"/>'],
    alert: ["Alert", "red",
      '<path d="M11 3.8a1.2 1.2 0 0 1 2 0l8.4 15a1.2 1.2 0 0 1-1 1.7H3.6a1.2 1.2 0 0 1-1-1.7zM12 8.5V13"/>' +
      '<circle cx="12" cy="16.5" r=".9" fill="currentColor" stroke="none"/>'],
    disk: ["Disk", "purple",
      '<rect x="3.5" y="2.5" width="17" height="19" rx="2"/><circle cx="10.3" cy="10.2" r="4.6"/>' +
      '<circle cx="10.3" cy="10.2" r=".9" fill="currentColor" stroke="none"/>' +
      '<path d="m12.2 13.3 5.2 3.8-1-5.9M6.5 18.4H9"/>'],
  },
};
