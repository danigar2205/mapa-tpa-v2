/* Mapa TPA — service worker prudente para poder instalar la web.
   Versión 2 (2026-12-19): no cachea nada y ya no intercepta la
   red; horarios, tiempo real, teselas y registro van directos a
   la red, para no servir datos viejos ni romper actualizaciones
   en el móvil. Al activarse borra cualquier caché anterior. */
self.addEventListener("install", function () {
  self.skipWaiting();
});
self.addEventListener("activate", function (evento) {
  evento.waitUntil(
    caches.keys().then(function (claves) {
      return Promise.all(claves.map(function (clave) {
        return caches.delete(clave);
      }));
    }).then(function () { return self.clients.claim(); })
  );
});
