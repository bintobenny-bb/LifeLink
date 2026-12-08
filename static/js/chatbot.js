// ========================================
// LIFELINK AI CHATBOT
// ========================================

const toggle = document.getElementById("chatbot-toggle");
const chatWindow = document.getElementById("chatbot-window");
const closeBtn = document.getElementById("chatbot-close");

const chatForm = document.getElementById("chatbot-form");
const chatInput = document.getElementById("chatbot-input");
const chatMessages = document.getElementById("chatbot-messages");
const typingIndicator = document.getElementById("typing-indicator");

// The chatbot is only rendered on the home page; stay silent elsewhere.
if (toggle && chatWindow && chatForm && chatMessages && typingIndicator) {
    const submitButton = chatForm.querySelector("button[type='submit']");
    const csrfInput = chatForm.querySelector("[name=csrfmiddlewaretoken]");

    // Open chatbot
    toggle.addEventListener("click", function () {
        chatWindow.style.display = "flex";
    });

    // Close chatbot
    closeBtn.addEventListener("click", function () {
        chatWindow.style.display = "none";
    });

    // Add message to chat
    function addMessage(message, sender) {
        const messageDiv = document.createElement("div");

        messageDiv.className = sender === "user"
            ? "user-message"
            : "bot-message";

        const messageText = document.createElement("div");

        if (sender === "bot" && typeof marked !== "undefined") {
            messageText.innerHTML = DOMPurify.sanitize(marked.parse(message));
        } else {
            messageText.textContent = message;
        }

        const timestamp = document.createElement("span");
        timestamp.className = "message-time";

        timestamp.textContent = new Date().toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit"
        });

        messageDiv.appendChild(messageText);
        messageDiv.appendChild(timestamp);

        chatMessages.appendChild(messageDiv);

        chatMessages.scrollTo({
            top: chatMessages.scrollHeight,
            behavior: "smooth"
        });
    }

    function setBusy(isBusy) {
        typingIndicator.style.display = isBusy ? "flex" : "none";
        chatInput.disabled = isBusy;
        submitButton.disabled = isBusy;
    }

    // Handle message submission
    chatForm.addEventListener("submit", async function (event) {
        event.preventDefault();

        const message = chatInput.value.trim();

        if (!message) return;

        addMessage(message, "user");
        chatMessages.appendChild(typingIndicator);
        chatInput.value = "";

        chatWindow.style.display = "flex";

        // Send message to Django AI backend
        try {
            setBusy(true);

            const response = await fetch(chatForm.dataset.apiUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfInput.value
                },
                body: JSON.stringify({
                    message: message
                })
            });

            const data = await response.json();
            setBusy(false);
            chatInput.focus();

            if (response.ok && data.success) {
                addMessage(data.response, "bot");
            } else {
                addMessage(data.error || "Sorry, I couldn't process your message.", "bot");
            }

        } catch (error) {
            setBusy(false);
            console.error("Chatbot error:", error);
            addMessage("Unable to connect to LifeLink AI. Please try again.", "bot");
        }
    });
}