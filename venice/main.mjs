// not Bend: private stdin/stdout framing between Freehand and the SDK. No raw errors on either pipe.
import { chat, models } from './transport.mjs';
try {
  const input = await Bun.stdin.json();
  const result = input.list === true ? JSON.stringify(await models()) : await chat(input.body, input.token);
  await Bun.write(Bun.stdout, result);
} catch (err) {
  process.exitCode = err.message === 'unsupported' ? 21 : /^HTTP (401|403)$/.test(err.message) ? 22 : 23;
}
