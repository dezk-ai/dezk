/* Prism reads these two settings from the global scope when its core module runs,
 * so this module runs first. The worker answers only its own messages; Prism's built-in worker
 * message handler, which answers with HTML, stays off. */
(self as any).Prism = {manual: true, disableWorkerMessageHandler: true};
export {};
