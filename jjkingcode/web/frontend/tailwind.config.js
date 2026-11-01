/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        brand: {
          50: '#fbf7f4',
          100: '#f6ebe5',
          200: '#edd8ce',
          300: '#dfbcac',
          400: '#cb9681',
          500: '#a95f43',
          600: '#944d34',
          700: '#7b3e2b',
          800: '#643426',
          900: '#532d22',
        },
        agri: {
          green: '#4e765b',
          red: '#a4433d',
          blue: '#657b88',
          yellow: '#b78437',
        }
      },
      fontFamily: {
        sans: [
          "-apple-system",
          "BlinkMacSystemFont",
          "Segoe UI",
          "Noto Sans CJK SC",
          "Noto Sans SC",
          "Microsoft YaHei",
          "sans-serif",
        ],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Monaco", "Consolas", "monospace"],
      },
    },
  },
  plugins: [],
}
