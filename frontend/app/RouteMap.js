"use client";

import { useEffect, useRef } from "react";
import "leaflet/dist/leaflet.css";

export default function RouteMap({ routes, bestRouteId, origin, destination }) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);

  useEffect(() => {
    let cancelled = false;

    async function renderMap() {
      if (!containerRef.current || !routes || routes.length === 0) return;
      const L = (await import("leaflet")).default;
      if (cancelled) return;

      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
      }

      const map = L.map(containerRef.current, { scrollWheelZoom: false });
      mapRef.current = map;

      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "&copy; OpenStreetMap contributors",
        maxZoom: 19,
      }).addTo(map);

      const allLatLngs = [];

      // Draw non-best routes first in grey, then best route on top in green
      const ordered = [...routes].sort((a, b) =>
        a.id === bestRouteId ? 1 : b.id === bestRouteId ? -1 : 0
      );

      for (const route of ordered) {
        const coords = route.geometry?.coordinates || [];
        const latLngs = coords.map(([lon, lat]) => [lat, lon]);
        if (latLngs.length === 0) continue;
        allLatLngs.push(...latLngs);

        const isBest = route.id === bestRouteId;
        const poly = L.polyline(latLngs, {
          color: isBest ? "#15803d" : "#64748b",
          weight: isBest ? 6 : 4,
          opacity: isBest ? 0.95 : 0.7,
          dashArray: isBest ? null : "6, 6",
        }).addTo(map);

        poly.bindPopup(
          `<strong>Route ${route.id}${isBest ? " (Recommended)" : ""}</strong><br/>` +
            `${route.summary}<br/>` +
            `${route.distance_km.toFixed(1)} km · ~${route.duration_min.toFixed(0)} min (free-flow)`
        );
      }

      if (origin) {
        L.circleMarker([origin.latitude, origin.longitude], {
          radius: 7,
          color: "#1d4ed8",
          fillColor: "#3b82f6",
          fillOpacity: 1,
        })
          .addTo(map)
          .bindPopup(`<strong>Origin:</strong> ${origin.name}`);
      }

      if (destination) {
        L.circleMarker([destination.latitude, destination.longitude], {
          radius: 7,
          color: "#991b1b",
          fillColor: "#ef4444",
          fillOpacity: 1,
        })
          .addTo(map)
          .bindPopup(`<strong>Destination:</strong> ${destination.name}`);
      }

      if (allLatLngs.length > 0) {
        map.fitBounds(L.latLngBounds(allLatLngs), { padding: [24, 24] });
      }
    }

    renderMap();

    return () => {
      cancelled = true;
      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
      }
    };
  }, [routes, bestRouteId, origin, destination]);

  return (
    <div>
      <div className="legend">
        <span className="legend-item">
          <span className="legend-swatch swatch-best" /> Recommended route
        </span>
        <span className="legend-item">
          <span className="legend-swatch swatch-normal" /> Alternative routes
        </span>
      </div>
      <div ref={containerRef} className="leaflet-container-box" />
    </div>
  );
}
