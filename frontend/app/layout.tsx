import type { Metadata } from "next";
import { Inter, JetBrains_Mono, Space_Grotesk } from "next/font/google";
import "./globals.css";
import { THEME_INIT_SCRIPT } from "../lib/themeScript";
import { Toaster } from "../components/Toaster";

const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
  display: "swap",
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-mono",
  display: "swap",
});

const spaceGrotesk = Space_Grotesk({
  subsets: ["latin"],
  variable: "--font-heading",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Adra-AI — AI Codebase Intelligence",
  description: "Generate full-stack applications, edit existing repositories, and get intelligent code assistance powered by advanced AI agents.",
  icons: {
    icon: "/favicon.ico",
    shortcut: "/favicon-16x16.png",
    apple: "/apple-touch-icon.png",
  },
  manifest: "/manifest.webmanifest",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    // data-theme is set by THEME_INIT_SCRIPT before paint, so it differs from the server HTML.
    <html lang="en" data-theme="dark" suppressHydrationWarning className={`${inter.variable} ${jetbrainsMono.variable} ${spaceGrotesk.variable}`}>
      <head>
        {/* The site has its own dark theme; this tells the Dark Reader extension not to recolour it */}
        <meta name="darkreader-lock" />
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
        <link rel="icon" href="/favicon.ico" />
        <link rel="apple-touch-icon" href="/apple-touch-icon.png" />
        <script
          dangerouslySetInnerHTML={{
            __html: `
              (function() {
                try {
                  const token = localStorage.getItem('token');
                  window.__AUTH_STATE__ = { isLoggedIn: !!token };
                  if (token) {
                    const path = window.location.pathname;
                    if (path === '/' || path === '/auth/signin' || path === '/auth/signin/') {
                      window.location.replace('/dashboard');
                    }
                  }
                } catch (e) {
                  window.__AUTH_STATE__ = { isLoggedIn: false };
                }
              })();
            `,
          }}
        />
      </head>
      <body className="antialiased">
        {children}
        <Toaster />
      </body>
    </html>
  );
}
