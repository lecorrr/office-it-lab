// n8n calls itself healthy a little before its workflows listen. Without its token the lead
// form answers 403, and that is the sign that they do.
const LEAD_FORM = 'http://127.0.0.1:8833/webhook/lead';

for (let second = 0; second < 60; second++) {
	const answer = await fetch(LEAD_FORM, { method: 'POST' }).catch(() => null);
	if (answer?.status === 403) process.exit(0);
	await new Promise((resolve) => setTimeout(resolve, 1000));
}
console.error('n8n runs, but its workflows did not start: docker compose logs n8n');
process.exit(1);
