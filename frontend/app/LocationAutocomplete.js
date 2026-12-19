"use client";

import { useEffect, useRef, useState } from "react";

function getApiBaseUrl() {
  const configured = process.env.NEXT_PUBLIC_API_URL;
  if (configured && configured.trim().length > 0) {
    return configured.trim().replace(/\/+$/, "");
  }
  return "http://localhost:8000";
}

export default function LocationAutocomplete({
  id,
  label,
  placeholder,
  value,
  resolved,
  onChangeQuery,
  onSelect,
  required = true,
}) {
  const [suggestions, setSuggestions] = useState([]);
  const [isOpen, setIsOpen] = useState(false);
  const [searching, setSearching] = useState(false);
  const [userTyped, setUserTyped] = useState(false);
  const wrapperRef = useRef(null);

  useEffect(() => {
    function handleClickOutside(event) {
      if (wrapperRef.current && !wrapperRef.current.contains(event.target)) {
        setIsOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  useEffect(() => {
    const trimmed = value.trim();
    if (!userTyped || trimmed.length < 3) {
      setSuggestions([]);
      setSearching(false);
      return;
    }

    let cancelled = false;
    setSearching(true);
    const timer = setTimeout(async () => {
      try {
        const baseUrl = getApiBaseUrl();
        const resp = await fetch(
          `${baseUrl}/geocode?q=${encodeURIComponent(trimmed)}`
        );
        if (!resp.ok) {
          if (!cancelled) setSuggestions([]);
          return;
        }
        const data = await resp.json();
        if (!cancelled) {
          setSuggestions(Array.isArray(data.results) ? data.results : []);
          setIsOpen(true);
        }
      } catch {
        if (!cancelled) setSuggestions([]);
      } finally {
        if (!cancelled) setSearching(false);
      }
    }, 350);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [value, userTyped]);

  function handleInputChange(e) {
    setUserTyped(true);
    setIsOpen(true);
    onChangeQuery(e.target.value);
  }

  function handlePickSuggestion(item) {
    setUserTyped(false);
    setIsOpen(false);
    setSuggestions([]);
    onSelect(item);
  }

  return (
    <div className="field autocomplete-field" ref={wrapperRef}>
      <label htmlFor={id}>{label}</label>
      <div className="autocomplete-wrap">
        <input
          id={id}
          type="text"
          placeholder={placeholder}
          value={value}
          onChange={handleInputChange}
          onFocus={() => {
            if (suggestions.length > 0) setIsOpen(true);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") setIsOpen(false);
          }}
          autoComplete="off"
          required={required}
        />

        {isOpen && (searching || suggestions.length > 0 || (userTyped && value.trim().length >= 3)) && (
          <ul className="autocomplete-list" role="listbox" aria-label={`${label} suggestions`}>
            {searching && (
              <li className="autocomplete-status">Searching locations...</li>
            )}
            {!searching && suggestions.length === 0 && (
              <li className="autocomplete-status">No matching places found</li>
            )}
            {!searching &&
              suggestions.map((item, idx) => (
                <li key={`${item.latitude}-${item.longitude}-${idx}`}>
                  <button
                    type="button"
                    className="autocomplete-item"
                    onMouseDown={(e) => {
                      e.preventDefault();
                      handlePickSuggestion(item);
                    }}
                  >
                    <span className="autocomplete-name">{item.name}</span>
                    <span className="autocomplete-coords">
                      {item.latitude.toFixed(4)}, {item.longitude.toFixed(4)}
                    </span>
                  </button>
                </li>
              ))}
          </ul>
        )}
      </div>

      {resolved && (
        <small className="resolved-note">
          Resolved: {resolved.name} ({resolved.latitude.toFixed(4)},{" "}
          {resolved.longitude.toFixed(4)})
        </small>
      )}
    </div>
  );
}
