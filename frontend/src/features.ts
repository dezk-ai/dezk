/* docs/editions.md: the feature groups of extensions that this edition offers.
 * The app records the bootstrap's `shell.features` once, and a component asks `offers` before it
 * reads a route of a group, so the Community Edition asks for no route that it does not serve.
 * An older server sends no groups, and a page that has no bootstrap records none: then each group
 * is offered, as in an edition with every group. An edition that registers no group sends an empty map:
 * then no group is offered. This is display data; the server guards each route. */
export type Features = Record<string, boolean> | undefined;
let current: Features;

export function setFeatures(features: Features) {
  current = features;
}

/** Whether this edition offers a feature group; with no groups recorded, it offers each,
 * and with an empty map, none. */
export function offers(group: string, features: Features = current): boolean {
  if (!features) return true;
  return group in features ? features[group] !== false : Object.keys(features).length > 0;
}
