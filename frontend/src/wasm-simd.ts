/* Minimal runtime probe for WebAssembly relaxed-SIMD support without pulling worker or ORT dependencies. */

// Minimal valid WASM module using i8x16.relaxed_swizzle (0xfd 0x80 0x02).
const RELAXED_SIMD_PROBE = new Uint8Array([
  0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00,
  0x01, 0x07, 0x01, 0x60, 0x02, 0x7b, 0x7b, 0x01, 0x7b,
  0x03, 0x02, 0x01, 0x00,
  0x0a, 0x0b, 0x01, 0x09, 0x00, 0x20, 0x00, 0x20, 0x01, 0xfd, 0x80, 0x02, 0x0b,
]);

let cachedRelaxedSimd: boolean | null = null;

/** Return whether this runtime supports WebAssembly relaxed SIMD instructions. */
export function supportsRelaxedSimd(): boolean {
  if (cachedRelaxedSimd !== null) return cachedRelaxedSimd;
  try {
    cachedRelaxedSimd = typeof WebAssembly !== 'undefined'
      && typeof WebAssembly.validate === 'function'
      && WebAssembly.validate(RELAXED_SIMD_PROBE);
  } catch {
    cachedRelaxedSimd = false;
  }
  return cachedRelaxedSimd;
}
