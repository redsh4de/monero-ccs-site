// @ts-check
import js from "@eslint/js";
import eslintPluginAstro from "eslint-plugin-astro";
import { defineConfig } from "eslint/config";
import tseslint from "typescript-eslint";

export default defineConfig([
  {
    name: "ignores",
    ignores: ["dist/**", ".astro/**"],
  },

  js.configs.recommended,
  ...tseslint.configs["recommended"],

  ...eslintPluginAstro.configs["recommended"],
  ...eslintPluginAstro.configs["flat/jsx-a11y-strict"],
]);
