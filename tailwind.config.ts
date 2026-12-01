import type { Config } from "tailwindcss";

// 토큰 이름은 pen.dev 변수와 같다(HANDOFF §3). 값은 globals.css 의 CSS 변수에 있다.
const v = (name: string) => `var(--${name})`;
const sev = (k: string) => ({
  DEFAULT: v(`sev-${k}`),
  bg: v(`sev-${k}-bg`),
  fg: v(`sev-${k}-fg`),
});

export default {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        brand: { DEFAULT: v("brand"), strong: v("brand-strong"), soft: v("brand-soft"), text: v("brand-text") },
        navy: v("navy"),
        canvas: v("canvas"),
        surface: v("surface"),
        line: { DEFAULT: v("line"), strong: v("line-strong") },
        ink: { DEFAULT: v("text"), 2: v("text-2"), 3: v("text-3") },
        "code-bg": v("code-bg"),
        "code-text": v("code-text"),
        sev: {
          critical: sev("critical"),
          high: sev("high"),
          medium: sev("medium"),
          low: sev("low"),
          info: sev("info"),
        },
        ok: { DEFAULT: v("ok"), bg: v("ok-bg"), fg: v("ok-fg") },
      },
      fontFamily: {
        sans: ["var(--font-inter)", "var(--font-ko)", "Pretendard", "Apple SD Gothic Neo", "Malgun Gothic", "Arial", "sans-serif"],
        mono: ["var(--font-jb-mono)", "SFMono-Regular", "Consolas", "monospace"],
      },
      fontSize: {
        "12": ["12px", "1.5"],
        "13": ["13px", "1.5"],
        "14": ["14px", "1.5"],
        "16": ["16px", "1.5"],
        "20": ["20px", "1.5"],
        "24": ["24px", "1.5"],
        "32": ["32px", "1.5"],
      },
      spacing: { sp4: "4px", sp8: "8px", sp12: "12px", sp16: "16px", sp24: "24px", sp32: "32px", sp48: "48px" },
      borderRadius: { r6: "6px", r10: "10px" },
      height: { "ctl-sm": "32px", "ctl-md": "40px" },
      minHeight: { "ctl-sm": "32px", "ctl-md": "40px" },
    },
  },
  plugins: [],
} satisfies Config;
