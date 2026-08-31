const form = document.querySelector("#chat");
const answer = document.querySelector("#answer");
const sources = document.querySelector("#sources");
const button = form.querySelector("button");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#question").value.trim();
  if (!message) return;
  button.disabled = true;
  answer.textContent = "Searching the catalogue…";
  sources.textContent = "";
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, source: document.querySelector("#source").value }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Request failed");
    answer.textContent = data.answer;
    for (const citation of data.citations || []) {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = citation.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = `${citation.title} (${citation.source})`;
      item.append(link);
      sources.append(item);
    }
  } catch (error) {
    answer.textContent = `Sorry, ${error.message}.`;
  } finally {
    button.disabled = false;
  }
});
