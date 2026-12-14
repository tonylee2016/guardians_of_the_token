// Allure 3 report config: `npx allure generate --config e2e/allurerc.mjs <results>`.
// A plain object (no `import "allure"`) so it loads without a local node_modules.
export default {
  name: "GOT end-to-end",
  output: "./allure-report",
  plugins: {
    awesome: {
      options: {
        reportName: "GOT end-to-end",
        groupBy: ["feature"],
      },
    },
  },
};
