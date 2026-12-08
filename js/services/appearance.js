/**
 * PoseXimi DESIGN SYSTEM — locked to Pink Rose palette and Be Vietnam Pro typography.
 */
const gradient = (a, b, c) => `linear-gradient(115deg, ${a}, ${b}, ${c})`;
const buttonGradient = (a, b) => `linear-gradient(110deg, ${a}, ${b})`;

export const BE_VIETNAM_PRO_FONT = '"Be Vietnam Pro", Arial, sans-serif';

export const ROSE_PALETTE = {
  id: "rose",
  label: "Rose Cream",
  swatches: ["#8c2044", "#f9e4eb", "#fffdfa"],
  tokens: {
    accent: "#8c2044",
    accentStrong: "#711835",
    surface: "#fffdfa",
    surfaceSoft: "#faeaf0",
    page: "#fbf7f4",
    text: "#342129",
    textSoft: "#89787e",
    stroke: "#eadbdb",
    hero: gradient("#f9e3e8", "#f8eae8", "#f4d9df"),
    login: "linear-gradient(148deg,#b44d72,#923557,#762641)",
    button: buttonGradient("#9a2850", "#7d1c3d"),
    heroInk: "#78213d",
  },
};

export const PALETTES = [ROSE_PALETTE];

export const FONTS = [
  {
    id: "be-vietnam-pro",
    label: "Be Vietnam Pro",
    body: BE_VIETNAM_PRO_FONT,
    heading: BE_VIETNAM_PRO_FONT,
    brand: BE_VIETNAM_PRO_FONT,
  },
];

const TOKEN_NAMES = {
  accent: "--accent",
  accentStrong: "--accent-strong",
  surface: "--surface",
  surfaceSoft: "--surface-soft",
  page: "--page",
  text: "--text-main",
  textSoft: "--text-soft",
  stroke: "--stroke",
  hero: "--hero-gradient",
  login: "--login-gradient",
  button: "--button-gradient",
  heroInk: "--hero-ink",
};
const KEY = "poseximi-appearance-v1";

export function getAppearance() {
  return { palette: "rose", font: "be-vietnam-pro" };
}

/** Apply locked Pink Rose palette and Be Vietnam Pro typography tokens. */
export function setAppearance() {
  const palette = ROSE_PALETTE;
  const font = FONTS[0];
  if (typeof document !== "undefined") {
    const html = document.documentElement;
    html.dataset.palette = palette.id;
    html.dataset.font = font.id;
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute("content", palette.tokens.page);
    for (const [name, varName] of Object.entries(TOKEN_NAMES)) {
      html.style.setProperty(varName, palette.tokens[name]);
    }
    html.style.setProperty("--font-body", font.body);
    html.style.setProperty("--px-font-body", font.body);
    html.style.setProperty("--font-heading", font.heading);
    html.style.setProperty("--px-font-display", font.heading);
    html.style.setProperty("--font-brand", font.brand);
    html.style.setProperty("--font-display-variation", "normal");
  }
  if (typeof localStorage !== "undefined") {
    try {
      localStorage.setItem(KEY, JSON.stringify({ palette: palette.id, font: font.id }));
    } catch {
      // Ignore storage errors in restricted environments.
    }
  }
  return { palette: palette.id, font: font.id };
}

export function initAppearance() {
  return setAppearance();
}
