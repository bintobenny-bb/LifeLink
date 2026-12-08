// ========================================
// LIFELINK ADMIN DASHBOARD HELPERS
// Shared, opt-in behaviours for the custom admin pages.
// ========================================

document.addEventListener("DOMContentLoaded", function () {
    // Clickable table rows: rows carrying data-href behave like links.
    document.querySelectorAll("tr[data-href]").forEach(function (row) {
        row.addEventListener("click", function (event) {
            if (event.target.closest("a, button, form, input, select")) {
                return;
            }

            window.location.assign(row.dataset.href);
        });

        row.addEventListener("keydown", function (event) {
            if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                window.location.assign(row.dataset.href);
            }
        });
    });

    // Confirmation dialog for forms marked with `.confirm-action`.
    const dialog = document.getElementById("adminConfirmDialog");

    if (!dialog) {
        return;
    }

    const title = document.getElementById("adminDialogTitle");
    const message = document.getElementById("adminDialogMessage");
    const icon = document.getElementById("adminDialogIcon");
    const cancelButton = document.getElementById("adminCancelButton");
    const confirmButton = document.getElementById("adminConfirmButton");
    let pendingForm = null;

    function closeDialog() {
        pendingForm = null;
        dialog.close();
    }

    document.querySelectorAll(".confirm-action").forEach(function (form) {
        form.addEventListener("submit", function (event) {
            event.preventDefault();
            pendingForm = form;

            title.textContent = form.dataset.confirmTitle || "Confirm action";
            message.textContent = form.dataset.confirmMessage || "Please confirm this action.";

            const isPositive = form.dataset.confirmTone !== "negative";
            icon.innerHTML = isPositive
                ? '<i class="fa-solid fa-circle-check" aria-hidden="true"></i>'
                : '<i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>';
            confirmButton.classList.toggle("approve", isPositive);
            confirmButton.textContent = form.dataset.confirmLabel || "Confirm";

            dialog.showModal();
        });
    });

    cancelButton.addEventListener("click", closeDialog);

    confirmButton.addEventListener("click", function () {
        if (!pendingForm) {
            return;
        }

        const formToSubmit = pendingForm;
        pendingForm = null;
        dialog.close();

        // Submit the original POST form so its CSRF token is kept.
        HTMLFormElement.prototype.submit.call(formToSubmit);
    });

    dialog.addEventListener("click", function (event) {
        if (event.target === dialog) {
            closeDialog();
        }
    });

    dialog.addEventListener("close", function () {
        pendingForm = null;
    });
});
