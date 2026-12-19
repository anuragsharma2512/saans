import "./globals.css";

export const metadata = {
  title: "Saans — Winter Smog & Fog Departure Optimizer",
  description:
    "Exposure-dose departure optimizer for winter smog and fog commutes in India, powered by Open-Meteo forecasts.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
