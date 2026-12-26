/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        bg: '#F7F6F2',
        surface: '#FFFFFF',
        ink: '#1F2933',
        primary: '#1F3A5F',
        border: '#D9D6CE',
        ok: '#2E7D4F',
        warn: '#B7791F',
        danger: '#B03A2E',
      },
      fontFamily: {
        sans: ['"Noto Sans"', '"Noto Sans Tamil"', '"Noto Sans Devanagari"', 'sans-serif'],
      },
    },
  },
  plugins: [],
};
