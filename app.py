import re
import secrets
from urllib.parse import urlencode

import requests
import streamlit as st
from groq import Groq

# ---------------------------------------------------------------------------
# Page Configuration & Custom Styling
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="LinkedIn Post Agent",
    page_icon="💼",
    layout="centered",
)

st.markdown(
    """
    <style>
    .stButton > button {
        border-radius: 8px;
        font-weight: 600;
        height: 2.8em;
    }
    .linkedin-signin-btn {
        display: block;
        width: 100%;
        background-color: #0A66C2;
        color: #FFFFFF !important;
        text-align: center;
        padding: 0.75rem 1rem;
        border-radius: 8px;
        font-weight: 600;
        font-size: 1rem;
        text-decoration: none;
        margin-bottom: 1rem;
        transition: background-color 0.2s ease;
    }
    .linkedin-signin-btn:hover {
        background-color: #004182;
        color: #FFFFFF !important;
    }
    .char-counter {
        font-size: 0.85rem;
        text-align: right;
        margin-top: -0.5rem;
        margin-bottom: 1rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# Secrets Validation
# ---------------------------------------------------------------------------
REQUIRED_SECRETS = [
    "GROQ_API_KEY",
    "LINKEDIN_CLIENT_ID",
    "LINKEDIN_CLIENT_SECRET",
    "LINKEDIN_REDIRECT_URI",
]

missing_secrets = [k for k in REQUIRED_SECRETS if k not in st.secrets or not st.secrets[k]]
if missing_secrets:
    st.error(
        f"Missing required secrets in `.streamlit/secrets.toml`: **{', '.join(missing_secrets)}**. "
        "Please configure them in Streamlit Community Cloud under **Settings → Secrets**."
    )
    st.stop()

GROQ_API_KEY = st.secrets["GROQ_API_KEY"]
LINKEDIN_CLIENT_ID = st.secrets["LINKEDIN_CLIENT_ID"]
LINKEDIN_CLIENT_SECRET = st.secrets["LINKEDIN_CLIENT_SECRET"]
LINKEDIN_REDIRECT_URI = st.secrets["LINKEDIN_REDIRECT_URI"]

# ---------------------------------------------------------------------------
# LinkedIn Native Unicode Formatting Engine
# ---------------------------------------------------------------------------
def _to_unicode_bold(text: str) -> str:
    result = []
    for ch in text:
        if "A" <= ch <= "Z":
            result.append(chr(0x1D5D4 + (ord(ch) - ord("A"))))
        elif "a" <= ch <= "z":
            result.append(chr(0x1D5EE + (ord(ch) - ord("a"))))
        elif "0" <= ch <= "9":
            result.append(chr(0x1D7EC + (ord(ch) - ord("0"))))
        else:
            result.append(ch)
    return "".join(result)


def _to_unicode_italic(text: str) -> str:
    result = []
    for ch in text:
        if "A" <= ch <= "Z":
            result.append(chr(0x1D608 + (ord(ch) - ord("A"))))
        elif "a" <= ch <= "z":
            result.append(chr(0x1D622 + (ord(ch) - ord("a"))))
        else:
            result.append(ch)
    return "".join(result)


def format_for_linkedin(raw_text: str) -> str:
    """
    Converts any stray Markdown headings, bold (**text**), or italic (*text*)
    into LinkedIn-safe Unicode Sans-Serif Bold/Italic characters and clean spacing.
    """
    # Convert Markdown headings (e.g., ## Heading) to Unicode Bold
    text = re.sub(
        r"^#{1,6}\s+(.+)$",
        lambda m: _to_unicode_bold(m.group(1).strip()),
        raw_text,
        flags=re.MULTILINE,
    )
    # Convert **bold** to Unicode Bold
    text = re.sub(
        r"\*\*(.+?)\*\*",
        lambda m: _to_unicode_bold(m.group(1)),
        text,
        flags=re.DOTALL,
    )
    # Convert *italic* or _italic_ to Unicode Italic
    text = re.sub(
        r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)",
        lambda m: _to_unicode_italic(m.group(1)),
        text,
    )
    text = re.sub(
        r"(?<!_)_(?!_)(.+?)(?<!_)_(?!_)",
        lambda m: _to_unicode_italic(m.group(1)),
        text,
    )
    # Clean up any residual backticks
    text = text.replace("`", "")
    return text.strip()


# ---------------------------------------------------------------------------
# LinkedIn OAuth 2.0 & REST API Helpers
# ---------------------------------------------------------------------------
LINKEDIN_AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
LINKEDIN_TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
LINKEDIN_USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
LINKEDIN_POSTS_URL = "https://api.linkedin.com/rest/posts"
LINKEDIN_UGC_URL = "https://api.linkedin.com/v2/ugcPosts"


def get_linkedin_auth_url() -> str:
    if "oauth_state" not in st.session_state:
        st.session_state["oauth_state"] = secrets.token_urlsafe(16)
    params = {
        "response_type": "code",
        "client_id": LINKEDIN_CLIENT_ID,
        "redirect_uri": LINKEDIN_REDIRECT_URI,
        "state": st.session_state["oauth_state"],
        "scope": "openid profile email w_member_social",
    }
    return f"{LINKEDIN_AUTH_URL}?{urlencode(params)}"


def exchange_code_for_token(code: str) -> dict:
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": LINKEDIN_CLIENT_ID,
        "client_secret": LINKEDIN_CLIENT_SECRET,
        "redirect_uri": LINKEDIN_REDIRECT_URI,
    }
    resp = requests.post(
        LINKEDIN_TOKEN_URL,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def fetch_linkedin_profile(access_token: str) -> dict:
    resp = requests.get(
        LINKEDIN_USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def publish_linkedin_post(access_token: str, member_sub: str, post_text: str) -> tuple[bool, str]:
    """
    Publishes text post using LinkedIn's modern /rest/posts API, falling back
    automatically to /v2/ugcPosts if needed.
    """
    author_urn = f"urn:li:person:{member_sub}"

    # 1. Primary: Modern LinkedIn Community Management / Posts REST API
    rest_headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "X-Restli-Protocol-Version": "2.0.0",
        "Linkedin-Version": "202411",
    }
    rest_payload = {
        "author": author_urn,
        "commentary": post_text,
        "visibility": "PUBLIC",
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }

    resp = requests.post(LINKEDIN_POSTS_URL, json=rest_payload, headers=rest_headers, timeout=20)
    if resp.status_code in (200, 201):
        post_id = resp.headers.get("x-restli-id", "Published")
        return True, f"Post published successfully! (ID: {post_id})"

    # 2. Fallback: Legacy /v2/ugcPosts API
    ugc_headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "X-Restli-Protocol-Version": "2.0.0",
    }
    ugc_payload = {
        "author": author_urn,
        "lifecycleState": "PUBLISHED",
        "specificContent": {
            "com.linkedin.ugc.ShareContent": {
                "shareCommentary": {"text": post_text},
                "shareMediaCategory": "NONE",
            }
        },
        "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"},
    }
    ugc_resp = requests.post(LINKEDIN_UGC_URL, json=ugc_payload, headers=ugc_headers, timeout=20)
    if ugc_resp.status_code in (200, 201):
        post_id = ugc_resp.json().get("id", "Published")
        return True, f"Post published successfully! (ID: {post_id})"

    return False, f"LinkedIn API Error ({resp.status_code}): {resp.text}"


# ---------------------------------------------------------------------------
# Groq AI Content Generation
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are an elite LinkedIn SEO Strategist, Ghostwriter, and Inbound Lead-Generation Expert.
Write a high-performing, viral-ready LinkedIn post based on the user's topic.

Follow this exact structure and rules:
1. HIGH-CONVERTING HOOK (Lines 1–2): Start with a bold, contrarian, curiosity-driven, or results-backed opening line that stops the scroll before the 'See more' fold.
2. SCANNABLE PRACTICAL INSIGHTS: Use short 1–2 sentence paragraphs, generous line breaks, and clean bullet points (using → or •) to deliver actionable frameworks, takeaways, or step-by-step value.
3. SEO OPTIMIZATION: Naturally weave high-intent industry keywords into the hook and body so LinkedIn search indexes the post.
4. LOW-FRICTION CTA: End with an engaging question or easy keyword trigger encouraging readers to comment or DM for deeper discussion.
5. HASHTAGS: Include 3 to 5 targeted, relevant hashtags at the very bottom.
6. FORMATTING RULES: Do NOT use raw Markdown syntax like **asterisks**, ## hashtags for headings, or backticks. Write plain, clean text (wrap key phrases in **double asterisks** ONLY if they should be converted to bold, or keep it clean). Keep total length well under 2,900 characters."""


def generate_post_with_groq(topic: str) -> str:
    client = Groq(api_key=GROQ_API_KEY)
    completion = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Write an SEO-optimized, high-engagement LinkedIn post about:\n\n{topic}",
            },
        ],
        temperature=0.7,
        max_tokens=1500,
    )
    raw_output = completion.choices[0].message.content or ""
    return format_for_linkedin(raw_output)


# ---------------------------------------------------------------------------
# Handle OAuth Callback from Query Parameters
# ---------------------------------------------------------------------------
query_params = st.query_params
if "code" in query_params and "linkedin_token" not in st.session_state:
    auth_code = query_params["code"]
    try:
        with st.spinner("Connecting your LinkedIn account..."):
            token_data = exchange_code_for_token(auth_code)
            access_token = token_data["access_token"]
            profile = fetch_linkedin_profile(access_token)

            st.session_state["linkedin_token"] = access_token
            st.session_state["linkedin_name"] = profile.get("name", "LinkedIn Member")
            st.session_state["linkedin_sub"] = profile.get("sub")
            st.query_params.clear()
            st.rerun()
    except Exception as exc:
        st.query_params.clear()
        st.error(f"LinkedIn authentication failed: {exc}")

elif "error" in query_params:
    err_desc = query_params.get("error_description", query_params["error"])
    st.query_params.clear()
    st.error(f"LinkedIn login cancelled or denied: {err_desc}")

# ---------------------------------------------------------------------------
# Main Application UI
# ---------------------------------------------------------------------------
st.title("💼 LinkedIn Post Agent")
st.caption("Generate SEO-optimized, native-formatted LinkedIn posts and publish in one click.")

# 1. Connection Bar
is_connected = bool(st.session_state.get("linkedin_token"))

if not is_connected:
    auth_url = get_linkedin_auth_url()
    st.markdown(
        f'<a href="{auth_url}" target="_self" class="linkedin-signin-btn">🔗 Sign in with LinkedIn</a>',
        unsafe_allow_html=True,
    )
else:
    col_status, col_disc = st.columns([4, 1])
    with col_status:
        st.success(f"Connected to LinkedIn as **{st.session_state['linkedin_name']}**")
    with col_disc:
        if st.button("Disconnect", use_container_width=True):
            for key in ["linkedin_token", "linkedin_name", "linkedin_sub", "oauth_state"]:
                st.session_state.pop(key, None)
            st.rerun()

st.divider()

# 2. Topic Input & Generation
topic_input = st.text_input(
    "What do you want to post about?",
    placeholder="e.g., 5 Node.js backend lessons I learned building real-world APIs...",
)

if st.button("✨ Generate LinkedIn Post", type="primary", use_container_width=True):
    if not topic_input.strip():
        st.warning("Please enter a topic first.")
    else:
        try:
            with st.spinner("Crafting your SEO-optimized LinkedIn post..."):
                generated = generate_post_with_groq(topic_input.strip())
                st.session_state["draft_post"] = generated
        except Exception as exc:
            st.error(f"Groq API error: {exc}")

# 3. Editable Preview & One-Click Publishing
if "draft_post" in st.session_state and st.session_state["draft_post"]:
    st.subheader("📝 Review & Edit Your Post")

    edited_post = st.text_area(
        "Post Preview (Native Unicode formatting applied)",
        value=st.session_state["draft_post"],
        height=340,
        max_chars=3000,
        label_visibility="collapsed",
    )
    st.session_state["draft_post"] = edited_post

    char_count = len(edited_post)
    color = "#16a34a" if char_count <= 2800 else ("#ea580c" if char_count <= 3000 else "#dc2626")
    st.markdown(
        f'<div class="char-counter" style="color: {color};">{char_count} / 3,000 characters</div>',
        unsafe_allow_html=True,
    )

    if is_connected:
        if st.button("🚀 Publish to LinkedIn", type="primary", use_container_width=True):
            if char_count == 0:
                st.warning("Post content cannot be empty.")
            elif char_count > 3000:
                st.error("Post exceeds LinkedIn's 3,000-character limit.")
            else:
                with st.spinner("Publishing directly to your LinkedIn feed..."):
                    ok, msg = publish_linkedin_post(
                        access_token=st.session_state["linkedin_token"],
                        member_sub=st.session_state["linkedin_sub"],
                        post_text=edited_post,
                    )
                if ok:
                    st.success(msg)
                    st.balloons()
                else:
                    st.error(msg)
    else:
        st.info("Sign in with LinkedIn above to publish this post directly with one click.")
