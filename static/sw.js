/* Mapa TPA — service worker prudente para poder instalar la web.
   No cachea nada: horarios, tiempo real y registro van siempre a la
   red, para no servir datos viejos ni romper actualizaciones. */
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
self.addEventListener("fetch", function (evento) {
  evento.respondWith(fetch(evento.request));
});
