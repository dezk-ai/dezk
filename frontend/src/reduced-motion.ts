/* The reduced-motion preference for script; a leaf module, so the page runtime can use it too. */
export const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;

/* A `behavior: 'smooth'` in script overrides the stylesheet's `scroll-behavior: auto`, so the script asks too (ADR 0178). */
export const scrollBehavior = (): ScrollBehavior => reducedMotion() ? 'auto' : 'smooth';
