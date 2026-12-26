// @ts-check
import mdx from "@astrojs/mdx";
import { defineConfig, passthroughImageService } from "astro/config";

export default defineConfig({
  site: "https://ccs.getmonero.org",
  build: { format: "preserve", inlineStylesheets: "never" },
  integrations: [mdx()],
  image: { service: passthroughImageService() },
  // one stylesheet for every page, and no data: URLs, which a CSP would have to allow.
  // cssTarget adds the prefixes Safari needs, and replaces light-dark().
  vite: {
    build: { assetsInlineLimit: 0, cssCodeSplit: false, cssTarget: "ios16.4" },
  },
  markdown: { syntaxHighlight: false },
});
