/** @type {import("stylelint").Config} */
export default {
  extends: "stylelint-config-standard",
  overrides: [{ files: "**/*.astro", customSyntax: "postcss-html" }],
  plugins: ["stylelint-no-unsupported-browser-features"],
  rules: {
    "selector-pseudo-class-no-unknown": [
      true,
      { ignorePseudoClasses: ["global"] },
    ],
    "plugin/no-unsupported-browser-features": [
      true,
      {
        browsers: ["> 1% and last 1 versions and not dead", "Firefox ESR"],
        severity: "error",
        ignorePartialSupport: true,
      },
    ],
  },
};
