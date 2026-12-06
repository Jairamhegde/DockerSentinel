# DockerSentinel interface (frontend)

React + Vite. `npm run build` writes the finished page to `../sentinel/interface/static`, which `sentinel gui` serves and which is included in the Python package. **Users never need Node**; it is only needed to change the interface.

```bash
npm install
npm test            # unit tests of the helper code (Node's built-in test runner)
npm run build       # -> ../sentinel/interface/static   (commit the result)

# live-reload while developing:
sentinel gui --no-browser --port 8765      # terminal 1: prints the address with the token
npm run dev                                # terminal 2: open the dev address with  #token=<same token>
```

Layout:

```
src/api.js          every call to the server (token, timeout, errors)
src/token.js        reads the access token from the address
src/hooks.js        usePolling (auto refresh) and useAction (button + message)
src/components.jsx  shared building blocks
src/format.js       pure helpers for showing values (tested)
src/pages/*.jsx     one file per page
src/styles.css      all styling (colours are variables; light and dark follow the system)
```
