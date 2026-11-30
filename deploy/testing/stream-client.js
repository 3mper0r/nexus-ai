// TEST ONLY (M6 audit): streams one scripted answer straight from the API inside the
// deployed stack and prints one line per event, so deploy/acceptance.sh can interrupt the
// API mid-answer. Run inside the web container: node - < stream-client.js
// Env: STREAM_EMAIL, STREAM_PASSWORD. Output: "CONV <id>", "DELTA <n>", then "END" or
// "STREAM-ERROR <code>".
const api = "http://api:8000/api/v1";

async function main() {
  const login = await fetch(`${api}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: process.env.STREAM_EMAIL, password: process.env.STREAM_PASSWORD }),
  });
  const session = await login.json();
  const headers = {
    Authorization: `Bearer ${session.session_token}`,
    "X-CSRF-Token": session.csrf_token,
    "Content-Type": "application/json",
  };
  const conversation = await (await fetch(`${api}/conversations`, { method: "POST", headers, body: "{}" })).json();
  console.log(`CONV ${conversation.id}`);
  const response = await fetch(`${api}/conversations/${conversation.id}/messages`, {
    method: "POST",
    headers: { ...headers, Accept: "text/event-stream" },
    body: JSON.stringify({ content: "How long are customer records kept?" }),
  });
  const decoder = new TextDecoder();
  let buffered = "";
  let deltas = 0;
  try {
    for await (const chunk of response.body) {
      buffered += decoder.decode(chunk, { stream: true });
      const lines = buffered.split(/\r?\n/);
      buffered = lines.pop() ?? "";
      for (const line of lines) {
        if (line.trim() === "event: delta") console.log(`DELTA ${++deltas}`);
      }
    }
    console.log("END");
  } catch (error) {
    console.log(`STREAM-ERROR ${error.cause?.code ?? error.message}`);
  }
}

main().catch((error) => {
  console.log(`CLIENT-ERROR ${error.message}`);
  process.exit(1);
});
