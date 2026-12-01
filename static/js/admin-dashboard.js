document.querySelectorAll(".donor-row, .patient-row").forEach((row) => {
    row.addEventListener("click", (event) => {
        if (event.target.closest("a, button, form, input, select")) {
            return;
        }

        window.location.assign(row.dataset.href);
    });

    row.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            window.location.assign(row.dataset.href);
        }
    });
});
