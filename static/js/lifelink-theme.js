(function () {
    "use strict";

    var STORAGE_KEY = "lifelink-theme";

    function resolvePreferredTheme() {
        try {
            var saved = window.localStorage.getItem(STORAGE_KEY);
            if (saved === "dark" || saved === "light") {
                return saved;
            }
        } catch (err) {
            // Ignore storage access errors in private contexts.
        }
        return "light";
    }

    function applyTheme(theme) {
        var resolved = theme === "dark" ? "dark" : "light";
        document.documentElement.setAttribute("data-theme", resolved);
        document.documentElement.style.colorScheme = resolved;
        updateToggleLabels(resolved);
    }

    function updateToggleLabels(theme) {
        var buttons = document.querySelectorAll("[data-theme-toggle]");
        buttons.forEach(function (btn) {
            var icon = btn.querySelector("i");
            var label = btn.querySelector("[data-theme-label]");
            var isDark = theme === "dark";
            btn.setAttribute("aria-pressed", isDark ? "true" : "false");
            if (icon) {
                icon.className = isDark ? "fa-solid fa-sun" : "fa-solid fa-moon";
            }
            if (label) {
                label.textContent = isDark ? "Premium Light" : "Premium Dark";
            }
        });
    }

    // Apply immediately before paint to avoid theme flash.
    applyTheme(resolvePreferredTheme());

    window.LifeLinkTheme = {
        get: resolvePreferredTheme,
        set: function (theme) {
            try {
                window.localStorage.setItem(STORAGE_KEY, theme);
            } catch (err) {
                // Ignore storage errors.
            }
            applyTheme(theme);
        },
        toggle: function () {
            var current = document.documentElement.getAttribute("data-theme") || "light";
            var next = current === "dark" ? "light" : "dark";
            this.set(next);
            return next;
        },
    };

    document.addEventListener("DOMContentLoaded", function () {
        applyTheme(resolvePreferredTheme());

        document.addEventListener("click", function (event) {
            var toggleBtn = event.target.closest("[data-theme-toggle]");
            if (toggleBtn) {
                event.preventDefault();
                window.LifeLinkTheme.toggle();
                return;
            }

            var menuBtn = event.target.closest("[data-mobile-sidebar-toggle]");
            if (menuBtn) {
                event.preventDefault();
                document.body.classList.toggle("sidebar-open");
                var backdrop = document.querySelector(".mobile-sidebar-backdrop");
                if (backdrop) {
                    backdrop.classList.toggle(
                        "open",
                        document.body.classList.contains("sidebar-open")
                    );
                }
                return;
            }

            if (event.target.classList.contains("mobile-sidebar-backdrop")) {
                document.body.classList.remove("sidebar-open");
                event.target.classList.remove("open");
                return;
            }

            var pwdToggle = event.target.closest("[data-password-toggle]");
            if (pwdToggle) {
                event.preventDefault();
                var targetId = pwdToggle.getAttribute("data-password-toggle");
                var input = document.getElementById(targetId);
                if (input) {
                    var showing = input.type === "text";
                    input.type = showing ? "password" : "text";
                    pwdToggle.textContent = showing ? "Show" : "Hide";
                }
            }
        });

        // Inject mobile menu button automatically on portal/admin topbars if missing.
        var topbar = document.querySelector(".topbar, .portal-topbar");
        var sidebar = document.querySelector(".sidebar, .portal-sidebar");
        if (topbar && sidebar && !topbar.querySelector("[data-mobile-sidebar-toggle]")) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "mobile-nav-toggle";
            btn.setAttribute("data-mobile-sidebar-toggle", "true");
            btn.setAttribute("aria-label", "Toggle navigation menu");
            btn.innerHTML = '<i class="fa-solid fa-bars" aria-hidden="true"></i>';
            topbar.insertBefore(btn, topbar.firstChild);

            if (!document.querySelector(".mobile-sidebar-backdrop")) {
                var backdrop = document.createElement("div");
                backdrop.className = "mobile-sidebar-backdrop";
                document.body.appendChild(backdrop);
            }
        }
    });
})();
