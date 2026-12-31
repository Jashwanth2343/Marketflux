/**
 * Minimal geometric brand mark for MarketFlux.
 * Three clean slanted bars — monochrome currentColor, no glow, no gradients.
 */
export default function BrandMark({ className = 'w-5 h-5' }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <path d="M4.5 18.5L8.2 5.5H11.2L7.5 18.5H4.5Z" fill="currentColor" />
      <path d="M10.4 18.5L13.3 8.5H16.2L13.3 18.5H10.4Z" fill="currentColor" fillOpacity="0.68" />
      <path d="M16.2 18.5L18.1 12H20.8L18.9 18.5H16.2Z" fill="currentColor" fillOpacity="0.38" />
    </svg>
  );
}
