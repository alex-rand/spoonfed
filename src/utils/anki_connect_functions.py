import json
import urllib.request
import urllib.error
import sqlite3
import re
from PyQt5.QtWidgets import QMessageBox

def request(action, **params):
    return {'action': action, 'params': params, 'version': 6}

# Function to send requests to Ankiconnect
def ankiconnect_invoke(calling_frame, action, **params):
    requestJson = json.dumps(request(action, **params)).encode('utf-8')
    try:
        response = json.load(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8765', requestJson)))
    except urllib.error.URLError as e:
        QMessageBox.critical(calling_frame, "Connection Error", "Unable to connect with your Anki profile: make sure Anki is currently open")
        return 1
    if len(response) != 2:
        raise Exception('response has an unexpected number of fields')
    if 'error' not in response:
        raise Exception('response is missing required error field')
    if 'result' not in response:
        raise Exception('response is missing required result field')
    if response['error'] is not None:
        raise Exception(response['error'])
    return response['result']

# Tag namespace used to record which verb lemma a verb-exploder card belongs to.
# Known verbs (for the i+1 feature) are derived live from these tags.
KNOWN_VERB_TAG_PREFIX = "verb::"


def verb_to_tag(verb):
    """Build the Anki tag that records a verb-exploded lemma.

    Anki uses spaces to separate tags, so any whitespace in the lemma is
    collapsed to underscores (reversed when the tag is read back).
    """
    return f"{KNOWN_VERB_TAG_PREFIX}{verb.strip().replace(' ', '_')}"


def load_known_verbs(deck_name):
    """Return the distinct verb lemmas already processed and exported via
    verb-exploder, read live from the 'Spoonfed Verb Exploder' cards in the
    given (language-specific) learned deck.

    Verbs are identified by the 'verb::<lemma>' tag written at export time.
    Because the deck is language- and user-specific (per the active
    configuration), the returned set is automatically scoped to that learner
    and language. Returns a sorted list (empty if none / Anki unreachable).
    """
    query = f'"deck:{deck_name}" "note:Spoonfed Verb Exploder"'
    note_ids = ankiconnect_invoke(None, 'findNotes', query=query)
    if not isinstance(note_ids, list) or not note_ids:
        return []

    notes_info = ankiconnect_invoke(None, 'notesInfo', notes=note_ids)
    if not isinstance(notes_info, list):
        return []

    # Case-insensitive dedup: collapse spelling variants (e.g. 'Gelmek' /
    # 'gelmek') under a casefolded key while keeping the first-seen spelling for
    # display. The stored tag is never altered, so Turkish 'İ' is not mangled.
    by_key = {}
    for info in notes_info:
        for tag in info.get('tags', []):
            if tag.startswith(KNOWN_VERB_TAG_PREFIX):
                lemma = tag[len(KNOWN_VERB_TAG_PREFIX):].replace('_', ' ').strip()
                if lemma:
                    by_key.setdefault(lemma.casefold(), lemma)
    return sorted(by_key.values(), key=str.casefold)


def create_new_card(deck_name, gpt_model, audio_provider, anki_model, fields, functionality, extra_tags=None):

    # The AnkiConnect API needs a particular nested structure to create a new note,
    # as documented under 'addNote' here: https://github.com/FooSoft/anki-connect

    tags = ["spoonfed", gpt_model, audio_provider, functionality]
    if extra_tags:
        tags.extend(extra_tags)

    # Structure the note according to AnkiConnect's requirements
    note = {
        'deckName': deck_name,
        'modelName': anki_model,
        'fields': fields,
        'tags': tags
    }
 
    # Call
    ankiconnect_invoke(None, 'addNote', note=note)
    
    return("success")

def check_suspended_status(note_ids):
    # The request for 'areSuspended' requires a list of card IDs
    params = {
        'cards': note_ids
    }

    # Call ankiconnect_invoke with the 'areSuspended' action and the card IDs
    result = ankiconnect_invoke(None, 'areSuspended', **params)

    return result

def get_model_names():
    
    result = ankiconnect_invoke(None, 'modelNames')
    
    return result

def fetch_user_configuration(calling_frame, user_id, configuration_name):
        """
        Fetches the user's language learning configurations from the database.
        """
        conn = None
        try:
            conn = sqlite3.connect('database.db')
            c = conn.cursor()

            # Fetch basic configuration details
            c.execute("""
                SELECT id, configuration_language, learned_deck, new_deck
                FROM language_configurations
                WHERE user_id=? AND configuration_name=?
            """, (user_id, configuration_name))
            config = c.fetchone()

            if config:
                config_id, config_language, learned_deck, new_deck = config

                # Fetch card types and fields
                c.execute("""
                    SELECT card_type_name, field_name
                    FROM card_types
                    JOIN card_fields ON card_types.card_type_id = card_fields.card_type_id
                    WHERE configuration_id=?
                """, (config_id,))
                cards_fields = c.fetchall()

                card_types_and_fields = {}
                for card_type, field in cards_fields:
                    if card_type not in card_types_and_fields:
                        card_types_and_fields[card_type] = []
                    card_types_and_fields[card_type].append(field)

                res = {
                    'configuration_language': config_language,
                    'learned_deck': learned_deck,
                    'new_deck': new_deck,
                    'card_types_and_fields': card_types_and_fields
                }
                
                # Always append default card types for cards generated by Spoonfed
                res['card_types_and_fields']['Spoonfed Verb Exploder'] = ['Text', 'Translation', 'Audio']
                
                return(res)
        
            else:
                QMessageBox.warning(calling_frame, "Configuration Error", "No configuration found for the given user_id and configuration_name")
                return None

        except sqlite3.Error as e:
            QMessageBox.critical(calling_frame, "Database Error", f"Database error: {e}")
            return None
        finally:
            if conn:
                conn.close()
                
def remove_non_language_tokens(text, language):
        """
        Removes all characters not belonging to the specified language from the given text.

        Parameters:
        - text (str): The text to be filtered.
        - language (str): The language based on which the filtering is to be done.

        Returns:
        - str: The filtered text containing only characters of the specified language.
        """
        # config/languages.yaml wins (shared with the Anki server); the
        # table below covers languages not configured there.
        from utils.verb_exploder_config import language_settings
        shared = language_settings(language) or {}
        if shared.get("chars"):
            pattern = shared["chars"]
        elif language == 'Hindi':
            pattern = "[^\u0900-\u097F \n]"
        elif language == 'Arabic':
            pattern = "[^\u0600-\u06FF \n]"
        elif language == 'Mandarin':
            pattern = "[^\u4e00-\u9fff \n]"
        elif language == 'French':
            pattern = "[^a-zA-ZÀ-ÿœŒ \n]"
        elif language == 'Turkish':
            pattern = "[^a-zA-ZÀ-ÿğĞıİşŞçÇöÖüÜ \n]"
        else:
            raise ValueError("Unsupported language")

        return re.sub(pattern, '', text)
    
def strip_html_and_cloze(text):
    # Remove HTML tags
    text = re.sub(r'<[^>]+>', '', text)
    # Remove Anki sound tags (e.g., "[sound:filename.mp3]")
    text = re.sub(r'\[sound:[^\]]+\]', '', text)
    # Remove Anki Cloze notation, keeping the visible text part (e.g., "{{c1::दे दो::…देना…}}" -> "दे दो देना")
    text = re.sub(r'\{\{c\d+::([^:]+)::[^}]+\}\}', r'\1', text)
    return text

def strip_punctuation(text):
    text = re.sub("\u0964", '', text)
    return text
    
def add_audio_flag(df):
    """
    Adds a 'no_audio' column to the dataframe. 
    This column is a boolean that indicates whether, for that row, 
    at least one existing text column contains the specific substring pattern '[sound:--othercharacters---.mp3]'.

    Args:
    df (pandas.DataFrame): The input dataframe.

    Returns:
    pandas.DataFrame: The dataframe with the 'no_audio' column added.
    """

    # Regular expression pattern to match the audio file string
    audio_pattern = re.compile(r'\[sound:[^\]]+\.mp3\]')

    # Function to check if a cell contains the specific substring pattern
    def contains_audio_string(x):
        if isinstance(x, str) and audio_pattern.search(x):
            return True
        return False

    # Apply the function across all text columns and check if any returns True
    df['no_audio'] = df.map(contains_audio_string).any(axis=1)
    
    # Inverting the boolean value as we need 'True' for 'no_audio'
    df['no_audio'] = ~df['no_audio']

    return df

def append_audio_file_to_notes(df, last_fields):
    
    success_count = 0
    error_list = []

    for index, row in df.iterrows():
        note_id = int(row['Note Id'])
        card_type = row['Card Type']
        audio_content = row['audio']

        if card_type in last_fields:
            field_to_update = last_fields[card_type]

            # Fetch current note content
            current_note_info = ankiconnect_invoke(None, "notesInfo", notes=[note_id])
            current_field_content = current_note_info[0]['fields'][field_to_update]['value']

            # Append audio content to the current content
            updated_content = current_field_content + audio_content

            # Prepare note_details for update
            note_details = {
                "note": {
                    "id": note_id,
                    "fields": {
                        field_to_update: updated_content
                    }
                }
            }

            # Make the update call
            ankiconnect_invoke(None, "updateNoteFields", **note_details)
            success_count += 1

    return {
        "success_count": success_count,
        "errors": error_list
    }
    
# Check for 'Verb Exploder' card type
def check_for_ve_card_type():

    has_ve = 'Spoonfed Verb Exploder' in get_model_names()
    
    return(has_ve)

# Create 'Verb Exploder' card type
def create_ve_card_type():
    
    params = {
        'modelName': "Spoonfed Verb Exploder",
        'inOrderFields': ["Text", "Translation", "Audio"],
        'css': 
            """.card {\n font-family: arial;\n font-size: 20px;\n text-align: center;\n color: black;\n background-color: white;\n}\n
            .target_verb { color: rgb(84, 212, 255)};
            """,
        'isCloze': True,
         'cardTemplates': [
            {
                "name": "Spoonfed Verb Exploder",
                "Front": "{{cloze:Text}}",
                "Back": "<div class='front'> {{cloze:Text}} <div class='back'><br/><br/>&mdash;<br/>{{Translation}}<br/><br/>{{Audio}}"
            }
        ]
    }
    
    res = ankiconnect_invoke('createModel', **params)
    
    return(res)
    
    
    
    
    
    
    
    
    
    
    
    
    