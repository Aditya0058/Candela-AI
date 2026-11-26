from flask import Flask, request, jsonify
from flask_cors import CORS

from agent.tools import ALL_TOOLS, TOOL_FUNCTIONS

import requests
import sqlite3
import uuid
import os
import json


app = Flask(__name__)
CORS(app)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE_PATH = os.path.join(BASE_DIR, "candela.db")


def get_db():
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    return conn



@app.route('/api/chats', methods=['GET'])
def get_chats():

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        "SELECT * FROM chats ORDER BY created_at DESC"
    )

    rows = cursor.fetchall()

    chats = [dict(row) for row in rows]

    conn.close()

    return jsonify(chats)


@app.route('/api/chats', methods=['POST'])
def create_chat():

    data = request.json

    chat_id = data.get('id')
    title = data.get('title')

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO chats (id, title)
        VALUES (?, ?)
        """,
        (chat_id, title)
    )

    conn.commit()
    conn.close()

    return jsonify({
        "status": "success",
        "id": chat_id
    }), 201


@app.route('/api/chats/<chat_id>', methods=['DELETE'])
def delete_chat(chat_id):

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        "DELETE FROM chats WHERE id = ?",
        (chat_id,)
    )

    conn.commit()
    conn.close()

    return jsonify({
        "status": "success"
    }), 200



@app.route('/api/chats/<chat_id>/messages', methods=['GET'])
def get_chat_messages(chat_id):

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT *
        FROM messages
        WHERE chat_id = ?
        ORDER BY created_at ASC
        """,
        (chat_id,)
    )

    rows = cursor.fetchall()

    messages = [dict(row) for row in rows]

    conn.close()

    return jsonify(messages)


def process_tool_calls(message_obj, credentials):

    # Safety check
    if isinstance(message_obj, str):

        return {
            "called": False,
            "content": message_obj
        }


    if (
        "tool_calls" in message_obj
        and message_obj["tool_calls"]
    ):

        tool_call = message_obj["tool_calls"][0]

        function_name = (
            tool_call["function"]["name"]
        )

        args = (
            tool_call["function"]["arguments"]
        )

        # OpenAI normally sends JSON string
        # Ollama may send dict
        if isinstance(args, str):

            try:
                arguments = json.loads(args)

            except Exception:

                return {
                    "called": False,
                    "error": (
                        "Could not parse tool arguments: "
                        + args
                    )
                }

        else:

            arguments = args


        if function_name in TOOL_FUNCTIONS:

            tool_credentials = {

                "send_message_on_telegram": {
                    "telegram_bot_token":
                        credentials.get(
                            "telegram_bot_token"
                        ),

                    "telegram_chat_id":
                        credentials.get(
                            "telegram_chat_id"
                        ),
                },

                "web_search": {
                    "web_search_api_key":
                        credentials.get(
                            "web_search_api_key"
                        ),
                },
            }

            extra_args = tool_credentials.get(
                function_name,
                {}
            )

            try:

                tool_result = TOOL_FUNCTIONS[
                    function_name
                ](
                    **arguments,
                    **extra_args
                )

            except Exception as e:

                tool_result = {
                    "error": str(e)
                }

            return {
                "called": True,
                "name": function_name,
                "result": tool_result,
                "assistant_message": message_obj
            }

        else:

            return {
                "called": False,
                "error":
                    f"Tool '{function_name}' not found."
            }


    content = ""

    if isinstance(message_obj, dict):

        content = message_obj.get(
            "content",
            ""
        )

    else:

        content = str(message_obj)

    return {
        "called": False,
        "content": content
    }


def convert_tools_to_google(tools):

    """
    Convert your existing OpenAI-style ALL_TOOLS
    into Google's Gemini functionDeclarations format.
    """

    function_declarations = []

    for tool in tools:

        if tool.get("type") != "function":
            continue

        function = tool["function"]

        declaration = {
            "name": function["name"],
            "description": function.get(
                "description",
                ""
            ),
        }

        if "parameters" in function:

            declaration["parameters"] = (
                function["parameters"]
            )

        function_declarations.append(
            declaration
        )

    return [
        {
            "functionDeclarations":
                function_declarations
        }
    ]



def convert_messages_to_google(messages):

    """
    Convert your existing OpenAI-style messages
    into Gemini contents format.
    """

    contents = []

    for message in messages:

        role = message.get("role")

       

        if role == "user":

            google_role = "user"

        elif role == "assistant":

            google_role = "model"

        else:

            # system messages are handled separately
            continue

        parts = []

        content = message.get(
            "content",
            ""
        )

        if content:

            parts.append({
                "text": content
            })


        if (
            role == "assistant"
            and message.get("tool_calls")
        ):

            for tool_call in message[
                "tool_calls"
            ]:

                function = tool_call[
                    "function"
                ]

                arguments = function.get(
                    "arguments",
                    {}
                )

                if isinstance(
                    arguments,
                    str
                ):

                    try:

                        arguments = json.loads(
                            arguments
                        )

                    except Exception:

                        arguments = {}

                parts.append({

                    "functionCall": {

                        "name":
                            function["name"],

                        "args":
                            arguments
                    }

                })


        elif role == "tool":

            tool_name = message.get(
                "name"
            )

            tool_result = message.get(
                "content",
                ""
            )

            try:

                parsed_result = json.loads(
                    tool_result
                )

            except Exception:

                parsed_result = tool_result

            parts.append({

                "functionResponse": {

                    "name":
                        tool_name,

                    "response": {

                        "result":
                            parsed_result

                    }
                }

            })

        if parts:

            contents.append({

                "role":
                    google_role,

                "parts":
                    parts

            })

    return contents



def process_google_response(result):

    """
    Extract either:

        normal text

    OR:

        Gemini functionCall
    """

    if "error" in result:

        error = result["error"]

        if isinstance(
            error,
            dict
        ):

            error = error.get(
                "message",
                str(error)
            )

        return {
            "called": False,
            "error": error
        }


    candidates = result.get(
        "candidates",
        []
    )

    if not candidates:

        return {
            "called": False,
            "content": ""
        }

    content = candidates[
        0
    ].get(
        "content",
        {}
    )

    parts = content.get(
        "parts",
        []
    )

    text_content = ""

    function_calls = []


    for part in parts:

        if "text" in part:

            text_content += (
                part["text"]
            )

        elif "functionCall" in part:

            function_calls.append(
                part["functionCall"]
            )


    if function_calls:

        return {

            "called": True,

            "function_call":
                function_calls[0],

            "raw_content":
                content
        }


    return {

        "called": False,

        "content":
            text_content
    }



def call_google_gemini(
    api_key,
    model_name,
    messages,
    system_prompt,
    max_iterations,
    credentials
):

    """
    Handles the complete Gemini conversation including
    function/tool calling.
    """


    url = (
        "https://generativelanguage.googleapis.com/"
        f"v1beta/models/{model_name}:generateContent"
    )

    params = {
        "key": api_key
    }

    headers = {
        "Content-Type":
            "application/json"
    }


    google_contents = (
        convert_messages_to_google(
            messages
        )
    )


    payload = {

        "systemInstruction": {

            "parts": [

                {
                    "text":
                        system_prompt
                }

            ]

        },

        "contents":
            google_contents,

        "tools":
            convert_tools_to_google(
                ALL_TOOLS
            )
    }

    for iteration in range(
        max_iterations
    ):

        print(
            f"Gemini iteration "
            f"{iteration + 1}"
        )

        try:

            response = requests.post(

                url,

                params=params,

                headers=headers,

                json=payload,

                timeout=120

            )

        except Exception as e:

            return (
                "Google Connection Error: "
                + str(e)
            )


        try:

            result = response.json()

        except Exception:

            return (
                "Google API Error: "
                "Invalid JSON response: "
                + response.text
            )


        if response.status_code != 200:

            error = result.get(
                "error",
                result
            )

            if isinstance(
                error,
                dict
            ):

                error = error.get(
                    "message",
                    str(error)
                )

            return (
                "Google API Error: "
                + str(error)
            )

        

        response_data = (
            process_google_response(
                result
            )
        )

        
        if response_data.get(
            "error"
        ):

            return (
                "Google API Error: "
                + str(
                    response_data[
                        "error"
                    ]
                )
            )

        
        if not response_data[
            "called"
        ]:

            return response_data.get(
                "content",
                ""
            )

        function_call = (
            response_data[
                "function_call"
            ]
        )

        function_name = (
            function_call[
                "name"
            ]
        )

        arguments = (
            function_call.get(
                "args",
                {}
            )
        )

        print(
            "Executing Google tool:",
            function_name
        )

      
        if (
            function_name
            not in TOOL_FUNCTIONS
        ):

            return (
                f"Agent Error: "
                f"Tool '{function_name}' "
                f"not found."
            )

        tool_credentials = {

            "send_message_on_telegram": {

                "telegram_bot_token":
                    credentials.get(
                        "telegram_bot_token"
                    ),

                "telegram_chat_id":
                    credentials.get(
                        "telegram_chat_id"
                    ),
            },

            "web_search": {

                "web_search_api_key":
                    credentials.get(
                        "web_search_api_key"
                    ),
            },

        }

        extra_args = (
            tool_credentials.get(
                function_name,
                {}
            )
        )


        try:

            tool_result = (
                TOOL_FUNCTIONS[
                    function_name
                ](
                    **arguments,
                    **extra_args
                )
            )

        except Exception as e:

            tool_result = {
                "error":
                    str(e)
            }

        print(
            "Tool result:",
            tool_result
        )

       
        payload[
            "contents"
        ].append({

            "role":
                "model",

            "parts": [

                {
                    "functionCall": {

                        "name":
                            function_name,

                        "args":
                            arguments

                    }
                }

            ]

        })

        payload[
            "contents"
        ].append({

            "role":
                "user",

            "parts": [

                {

                    "functionResponse": {

                        "name":
                            function_name,

                        "response": {

                            "result":
                                tool_result

                        }

                    }

                }

            ]

        })

    return (
        "Agent Error: Maximum tool "
        "execution limit reached. "
        "The AI got stuck in a loop."
    )



@app.route('/chats', methods=['POST'])
def chat():

    data = request.json or {}

   

    provider = data.get(
        "provider",
        "openai"
    )

    messages = data.get(
        "messages",
        []
    )

    chat_id = data.get(
        "chat_id"
    )

    model_name = data.get(
        "model",
        "gemma4:31b-cloud"
    )

    api_key = data.get(
        "api_key",
        ""
    )

    proxy_url = data.get(
        "proxy_url",
        "http://127.0.0.1:2026/api/chat"
    )


    telegram_bot_token = data.get(
        "telegram_bot_token",
        ""
    )

    telegram_chat_id = data.get(
        "telegram_chat_id",
        ""
    )

    web_search_api_key = data.get(
        "web_search_api_key",
        ""
    )

    user_credentials = {

        "telegram_bot_token":
            telegram_bot_token,

        "telegram_chat_id":
            telegram_chat_id,

        "web_search_api_key":
            web_search_api_key

    }

    if not messages:

        return jsonify({
            "error":
                "No messages provided."
        }), 400

    if not chat_id:

        return jsonify({
            "error":
                "chat_id is required."
        }), 400

   
    user_msg = messages[-1]

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO messages
        (id, chat_id, role, content)
        VALUES (?, ?, ?, ?)
        """,
        (
            user_msg.get(
                "id",
                str(uuid.uuid4())
            ),

            chat_id,

            user_msg.get(
                "role",
                "user"
            ),

            user_msg.get(
                "content",
                ""
            )
        )
    )

    conn.commit()
    conn.close()

  
    prompt_path = os.path.join(
        BASE_DIR,
        "prompts",
        "candela_system.txt"
    )

    try:

        with open(
            prompt_path,
            "r",
            encoding="utf-8"
        ) as file:

            system_prompt_text = (
                file.read().strip()
            )

    except Exception as e:

        return jsonify({
            "error":
                "Could not load system prompt: "
                + str(e)
        }), 500

    # GOOGLE
    

    if provider == "google":

        if not api_key:

            return jsonify({
                "error":
                    "Google API key is required."
            }), 400

        bot_answer = call_google_gemini(

            api_key=api_key,

            model_name=model_name,

            messages=messages,

            system_prompt=
                system_prompt_text,

            max_iterations=20,

            credentials=
                user_credentials

        )



    else:

        system_prompt = {

            "role":
                "system",

            "content":
                system_prompt_text

        }

        messages_with_system = (
            [system_prompt]
            + messages
        )

        headers = {

            "Content-Type":
                "application/json"

        }

        if api_key:

            headers[
                "Authorization"
            ] = (
                f"Bearer {api_key}"
            )

        payload = {

            "model":
                model_name,

            "messages":
                messages_with_system,

            "stream":
                False,

            "tools":
                ALL_TOOLS

        }

        try:

            max_iterations = 20

            bot_answer = None

            while (
                max_iterations > 0
            ):

                response = requests.post(

                    proxy_url,

                    json=payload,

                    headers=headers,

                    timeout=120

                )

                try:

                    result = (
                        response.json()
                    )

                except Exception:

                    bot_answer = (
                        "API Error: "
                        "Invalid JSON response: "
                        + response.text
                    )

                    break


                if "error" in result:

                    error_msg = (
                        result["error"]
                    )

                    if isinstance(
                        error_msg,
                        dict
                    ):

                        error_msg = (
                            error_msg.get(
                                "message",
                                str(error_msg)
                            )
                        )

                    bot_answer = (
                        "API Error: "
                        + str(
                            error_msg
                        )
                    )

                    break


                is_openai = (
                    "choices"
                    in result
                )

                if is_openai:

                    message_obj = (
                        result[
                            "choices"
                        ][0][
                            "message"
                        ]
                    )

                elif (
                    "message"
                    in result
                ):

                    message_obj = (
                        result[
                            "message"
                        ]
                    )

                else:

                    bot_answer = (
                        "Unexpected format: "
                        + str(result)
                    )

                    break

      

                tool_data = (
                    process_tool_calls(
                        message_obj,
                        user_credentials
                    )
                )

               

                if (
                    isinstance(
                        tool_data,
                        dict
                    )
                    and
                    tool_data.get(
                        "called"
                    )
                ):

                    print(
                        "Executing OpenAI "
                        "tool:",
                        tool_data[
                            "name"
                        ]
                    )


                    clean_assistant_msg = {

                        "role":
                            "assistant",

                        "content":
                            message_obj.get(
                                "content",
                                ""
                            ),

                        "tool_calls":
                            message_obj.get(
                                "tool_calls"
                            )

                    }

                    messages_with_system.append(
                        clean_assistant_msg
                    )

                  
                    tool_result_msg = {

                        "role":
                            "tool",

                        "content":
                            str(
                                tool_data[
                                    "result"
                                ]
                            )

                    }

                    if is_openai:

                        tool_result_msg[
                            "tool_call_id"
                        ] = (
                            message_obj[
                                "tool_calls"
                            ][0].get(
                                "id",
                                "default_id"
                            )
                        )

                    messages_with_system.append(
                        tool_result_msg
                    )


                    payload[
                        "messages"
                    ] = (
                        messages_with_system
                    )

                    max_iterations -= 1



                else:

                    bot_answer = (
                        tool_data.get(
                            "content",
                            ""
                        )
                    )

                    break



            if bot_answer is None:

                bot_answer = (
                    "Agent Error: "
                    "Maximum tool execution "
                    "limit reached. "
                    "The AI got stuck in a loop."
                )

        except Exception as e:

            bot_answer = (
                "Connection Error: "
                + str(e)
            )



    ai_msg_id = str(
        uuid.uuid4()
    )

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO messages
        (id, chat_id, role, content)
        VALUES (?, ?, ?, ?)
        """,
        (
            ai_msg_id,
            chat_id,
            "assistant",
            bot_answer
        )
    )

    conn.commit()
    conn.close()


    return jsonify({

        "response":
            bot_answer

    })



if __name__ == "__main__":

    app.run(
        debug=True,
        port=5000
    )