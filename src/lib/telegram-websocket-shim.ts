// GramJS receives our request-scoped WebSocket transport. Never load its Node
// websocket/native-addon implementation into the hosted Worker bundle.
export class w3cwebsocket {
  constructor() { throw new Error("Use the internal Telegram WebSocket transport."); }
}