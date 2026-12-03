# M8-04 step 0: the specification, the standards and an authorization server

Done before building the [HTTP design](m8-04-mcp-http-design.md), on 30 November 2026, by
reading public documents only. **No authorization server was run.**

**Read:** the extension's normative specification
([`oauth-client-credentials.mdx`](https://github.com/modelcontextprotocol/ext-auth/blob/main/specification/stable/oauth-client-credentials/2026-07-28/oauth-client-credentials.mdx),
revision 2026-07-28, in a `stable` folder, with no status label of its own), RFC 7523, RFC
10070, RFC 9068, RFC 8693, RFC 9728 and RFC 8707, and parts of Keycloak's documentation
(labelled 26.8.2). **Not read:** RFC 8414, RFC 6749 and 6750, and the OAuth 2.1 draft.

## What it adds to the design

| From | It says | So the build |
|---|---|---|
| The extension | an authorization server's metadata **MUST** list `token_endpoint_auth_methods_supported`, with the signing algorithms where signed assertions are used. Clients authenticate with a signed assertion (recommended) or a secret. It says nothing on the assertion's audience | the test authorization server publishes both. Secrets stay off (decided) |
| RFC 10070 (November 2026, updates RFC 7523) | the assertion's `aud` **MUST** be the authorization server's issuer identifier **as its only value**; the server **MUST** reject anything else, the token endpoint URL included | it is the authorization server's check. The test one enforces it, so the SDK's client is checked against it |
| RFC 7523 | `jti` and replay protection are optional | replay protection is the chosen product's setting. Nothing here assumes it |
| RFC 9068 | a resource server **MUST** check that the `typ` header is `at+jwt` or `application/at+jwt`, check issuer, audience, signature and expiry, and reject `alg: none`. RS256 must be supported | the verifier requires that type. It requires `iss`, `exp`, `iat`, `aud`, `sub` and `client_id`, and takes RS256 and ES256 only. It doesn't use `jti`, so doesn't require it |
| RFC 8693 | for a result that isn't an access token, `token_type` is `N_A`, and `issued_token_type` may be a URI of one's own. For a token someone else issued, `subject_token_type` says its format. A bad or unacceptable subject token **MUST** be `invalid_request`. TLS is required | the exchange sends `subject_token_type` `…:token-type:jwt` and asks for `urn:x-mute-guardrails:signed-context:v3`. It gets the context in `access_token`, with that type, `token_type` `N_A` and `expires_in`. The project owns no domain, hence the `x-` name. Plain HTTP is for loopback tests only |
| RFC 9728 | the metadata's `resource` **MUST** be identical to the URL the client used; the well-known path goes between the host and the resource's path. The identifier is an `https` URL | the configured public URL is published exactly as written. `http` is taken only for a loopback address, in local tests |
| RFC 8707 | an authorization server **SHOULD** limit a token's audience to the `resource` asked for, and may put something else there | the server accepts exactly its configured audience, and nothing beside it |

Nothing read contradicts the design. The token exchange is still our reading of the MCP
authorization page: RFC 8693 shows a resource server exchanging the token it received, but says
nothing about what MCP allows.

## Keycloak against the design's list

Keycloak is the one open-source server looked at. **This is from its documentation, which was
only partly read:** the Server Administration Guide is cut off before its chapter on clients.
"Not found" means not found in what was read.

| Needed | From the documentation |
|---|---|
| Client credentials, one client per agent | supported |
| `private_key_jwt` with a key per client | supported. Registering a key set inline for a pre-registered client: not found (a certificate upload is documented) |
| The assertion's audience is **only** the issuer (RFC 10070) | **gap.** By default it takes the issuer, the token endpoint and other endpoint URLs. No issuer-only setting was found |
| JWT access tokens, JWKS, RS256 or ES256 | supported |
| Header type `at+jwt` | supported, **off by default**, a setting per client |
| Audience exactly the MCP server | partly. The `resource` parameter is **experimental** and undocumented for client credentials. The supported way is an audience mapper in a client scope, which **adds** to other audiences. Removing the default `account` audience: no instructions found |
| A second audience for starting runs, never in the same token | not shown. Mappers add, so asking for both scopes would likely give both. The design refuses such a token; a client per audience may be needed |
| Tenant, agent and caller claims the client can't change | supported (a hard-coded claim mapper per client). `client_id` is there; `jti` wasn't found |
| Scope, 5-minute tokens, no refresh token | scope: supported. Five minutes per client: partly confirmed. No refresh token by default: indicated |
| Metadata with the two auth fields and `S256` | the metadata documents are served; **their fields weren't found** in what was read |
| Disabling a client stops new tokens | **not found** |
| A registrar with little power | **gap.** By default, managing a client's claim mappers needs permission to manage the whole realm. The other way allows chosen mapper types to client administrators, with no limit found on claim names or values |
| Token exchange (only for the unchosen variant) | supported, without a way to pass claim values |

**What this means.** Keycloak is still a candidate, **but it hasn't passed.** Before it is
adopted, someone has to run it and check: the `account` audience and single-audience tokens; the
metadata fields; what disabling a client does; the token lifetime and header type; and what the
registrar's credential can really do. Two gaps need a decision:

- **The assertion audience.** The SDK's client sends only the issuer. A server that also accepts
  other values doesn't meet RFC 10070. Accept that, or find a way to enforce it.
- **The registrar.** If its credential can set any claim, or manage the realm, it can make an
  agent for any tenant, which the design's [compromise table](m8-04-mcp-http-design.md#what-a-compromise-gets)
  already assumes. Keeping it as a small service of its own would limit who holds it.

The offline build doesn't depend on the choice: it uses a test authorization server with test
keys.
