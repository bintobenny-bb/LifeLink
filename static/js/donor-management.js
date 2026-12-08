// ========================================
// LIFELINK DONOR MANAGEMENT
// Availability confirmation dialog for the donor details page.
// ========================================

const availabilityDialog = document.getElementById("availabilityConfirmDialog");

if (availabilityDialog) {
    const title = document.getElementById("availabilityDialogTitle");
    const message = document.getElementById("availabilityDialogMessage");
    const icon = document.getElementById("availabilityDialogIcon");
    const cancelButton = document.getElementById("availabilityCancelButton");
    const confirmButton = document.getElementById("availabilityConfirmButton");
    let pendingForm = null;

    document.querySelectorAll(".availability-form").forEach((form) => {
        form.addEventListener("submit", (event) => {
            event.preventDefault();
            pendingForm = form;

            const statusInput = form.querySelector('input[name="availability"]');
            const makingAvailable = statusInput && statusInput.value === "available";
            title.textContent = form.dataset.confirmTitle || "Confirm availability change";
            message.textContent = form.dataset.confirmMessage || "Please confirm this action.";

            if (makingAvailable) {
                icon.innerHTML = '<i class="fa-solid fa-circle-check" aria-hidden="true"></i>';
                icon.classList.add("available");
                confirmButton.classList.add("available");
                confirmButton.textContent = "Mark Available";
            } else {
                icon.innerHTML = '<i class="fa-solid fa-circle-minus" aria-hidden="true"></i>';
                icon.classList.remove("available");
                confirmButton.classList.remove("available");
                confirmButton.textContent = "Mark Unavailable";
            }

            availabilityDialog.showModal();
        });
    });

    cancelButton.addEventListener("click", () => {
        pendingForm = null;
        availabilityDialog.close();
    });

    confirmButton.addEventListener("click", () => {
        if (!pendingForm) return;

        const formToSubmit = pendingForm;
        pendingForm = null;
        availabilityDialog.close();
        HTMLFormElement.prototype.submit.call(formToSubmit);
    });

    availabilityDialog.addEventListener("click", (event) => {
        if (event.target === availabilityDialog) {
            pendingForm = null;
            availabilityDialog.close();
        }
    });

    availabilityDialog.addEventListener("close", () => {
        pendingForm = null;
    });
}
