/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter", "system-ui", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "monospace"],
      },
      colors: {
        surface: {
          DEFAULT: "#0a0c14",
          card: "#101525",
          elevated: "#161d32",
          border: "#2a3350",
        },
        accent: {
          DEFAULT: "#2dd4bf",
          dim: "#14b8a6",
          glow: "#5eead4",
        },
        glow: {
          violet: "#8b5cf6",
        },
        semantic: {
          ok: "#34d399",
          warn: "#fbbf24",
          error: "#f87171",
          info: "#22d3ee",
          muted: "#7c89a8",
        },
      },
      boxShadow: {
        panel:
          "0 1px 3px rgba(0,0,0,0.45), 0 0 0 1px rgba(42,51,80,0.65), 0 0 20px -8px rgba(45,212,191,0.06)",
        "panel-lg":
          "0 8px 32px rgba(0,0,0,0.5), 0 0 0 1px rgba(42,51,80,0.5), 0 0 40px -12px rgba(45,212,191,0.12)",
        "accent-glow":
          "0 0 24px -4px rgba(45,212,191,0.35), 0 0 0 1px rgba(45,212,191,0.2)",
      },
      keyframes: {
        "pulse-soft": {
          "0%, 100%": { opacity: "1" },
          "50%": { opacity: "0.55" },
        },
        "pulse-ring": {
          "0%": { boxShadow: "0 0 0 0 rgba(45,212,191,0.45)" },
          "70%": { boxShadow: "0 0 0 8px rgba(45,212,191,0)" },
          "100%": { boxShadow: "0 0 0 0 rgba(45,212,191,0)" },
        },
        "fade-in-up": {
          from: { opacity: "0", transform: "translateY(10px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
        shimmer: {
          "100%": { transform: "translateX(100%)" },
        },
      },
      animation: {
        "pulse-soft": "pulse-soft 2.2s ease-in-out infinite",
        "pulse-ring": "pulse-ring 2s ease-out infinite",
        "fade-in-up": "fade-in-up 0.45s ease-out forwards",
        "fade-in-up-delayed": "fade-in-up 0.55s ease-out 0.08s forwards",
        shimmer: "shimmer 2s infinite",
      },
      transitionDuration: {
        layout: "280ms",
      },
    },
  },
  plugins: [],
};
