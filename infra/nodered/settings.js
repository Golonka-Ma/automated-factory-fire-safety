/**
 * Node-RED settings (PLAN §8, docs/CONFIG_REFERENCE.md §7.2).
 *
 * The whole directory infra/nodered is mounted as /data, so Node-RED reads and writes flows.json here.
 * The static dashboard in /data/ui is served at http://localhost:1880/ui/; the editor stays at /.
 * Settings that are not listed keep the Node-RED defaults.
 */
module.exports = {
    uiPort: process.env.PORT || 1880,

    flowFile: "flows.json",
    flowFilePretty: true,

    // The flows hold no credentials (anonymous broker), so nothing needs to be encrypted.
    credentialSecret: false,

    httpStatic: "/data/ui",
    httpStaticRoot: "/ui/",

    functionExternalModules: false,
    functionGlobalContext: {},

    logging: {
        console: {
            level: "info",
            metrics: false,
            audit: false,
        },
    },

    editorTheme: {
        tours: false,
        projects: {
            enabled: false,
        },
    },
};