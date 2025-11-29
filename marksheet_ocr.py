import openai
import base64
import json
import requests
import os
from dotenv import load_dotenv
from typing import Dict, Any

# Load environment variables
load_dotenv()

class MarksheetOCR:
    def __init__(self, api_key: str):
        """
        Initialize the MarksheetOCR with OpenAI API key
        
        Args:
            api_key (str): Your OpenAI API key
        """
        self.client = openai.OpenAI(api_key=api_key)
    
    def encode_image(self, image_path: str) -> str:
        """
        Encode image to base64 string
        
        Args:
            image_path (str): Path to the image file
            
        Returns:
            str: Base64 encoded image
        """
        with open(image_path, "rb") as image_file:
            return base64.b64encode(image_file.read()).decode('utf-8')
    
    def extract_marksheet_data(self, image_path: str) -> Dict[str, Any]:
        """
        Extract structured data from marksheet image
        
        Args:
            image_path (str): Path to the marksheet image
            
        Returns:
            Dict[str, Any]: Structured marksheet data in JSON format
        """
        
        # Encode the image
        base64_image = self.encode_image(image_path)
        
        # Create the prompt for GPT-4 Vision
        prompt = """
        Analyze this marksheet/exam result image and extract all information into a structured JSON format.
        
        Please extract:
        1. Student information (name, roll number, class/group)
        2. Institution details (name, location)
        3. Course information
        4. Date
        5. Question-wise marks for each subject/column (A, B, C, D, E)
        6. Any other relevant information
        
        Return the data in this JSON structure:
        {
            "institution": {
                "name": "institution name",
                "location": "location",
                "type": "university/college type"
            },
            "student": {
                "name": "student name",
                "roll_number": "roll number",
                "class_group": "class or group"
            },
            "course": {
                "number": "course number",
                "name": "course name"
            },
            "instructor": "instructor name",
            "date": "exam date",
            "marks": {
                "question_1": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_2": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_3": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_4": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_5": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_6": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_7": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark},
                "question_8": {"A": mark, "B": mark, "C": mark, "D": mark, "E": mark}
            },
            "totals": {
                "A": total_marks_A,
                "B": total_marks_B,
                "C": total_marks_C,
                "D": total_marks_D,
                "E": total_marks_E
            }
        }
        
        Use null for missing values and ensure all numbers are properly formatted.
        """
        
        try:
            response = self.client.chat.completions.create(
                model="gpt-4o",  # GPT-4 with vision capabilities
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": prompt
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{base64_image}",
                                    "detail": "high"
                                }
                            }
                        ]
                    }
                ],
                max_tokens=2000,
                temperature=0.1  # Low temperature for more consistent results
            )
            
            # Extract the JSON response
            response_text = response.choices[0].message.content
            
            # Try to parse JSON from the response
            try:
                # Sometimes the response might have additional text, so we look for JSON
                start_idx = response_text.find('{')
                end_idx = response_text.rfind('}') + 1
                json_str = response_text[start_idx:end_idx]
                
                return json.loads(json_str)
            except json.JSONDecodeError as e:
                print(f"Error parsing JSON: {e}")
                print(f"Response: {response_text}")
                return {"error": "Failed to parse JSON response", "raw_response": response_text}
                
        except Exception as e:
            return {"error": f"API call failed: {str(e)}"}

def main():
    """
    Example usage of the MarksheetOCR class
    """
    
    # Initialize with your OpenAI API key from Environment Variable
    API_KEY = os.getenv("OPENAI_API_KEY")

    if not API_KEY:
        print("Error: OPENAI_API_KEY not found in .env file or environment variables.")
        return
    
    # Create OCR instance
    ocr = MarksheetOCR(API_KEY)
    
    # Path to your marksheet image
    image_path = "test.jpeg"  # Replace with your image path
    
    # Simple check if file exists before running
    if not os.path.exists(image_path):
        print(f"Warning: Test image '{image_path}' not found. Please add an image to test.")
        return

    print("Processing marksheet image...")
    
    # Extract data
    result = ocr.extract_marksheet_data(image_path)
    
    # Print the result
    print(json.dumps(result, indent=2, ensure_ascii=False))
    
    # Optionally save to file
    with open("marksheet_data.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    
    print("\nData saved to marksheet_data.json")

# Alternative function for URL-based images
def extract_from_url(api_key: str, image_url: str) -> Dict[str, Any]:
    """
    Extract marksheet data from an image URL
    
    Args:
        api_key (str): OpenAI API key
        image_url (str): URL of the marksheet image
        
    Returns:
        Dict[str, Any]: Structured marksheet data
    """
    client = openai.OpenAI(api_key=api_key)
    
    prompt = """
    Analyze this marksheet and extract all data into JSON format with student info, 
    marks for each question (A, B, C, D, E columns), and institution details.
    """
    
    try:
        response = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": image_url}}
                    ]
                }
            ],
            max_tokens=2000
        )
        
        response_text = response.choices[0].message.content
        start_idx = response_text.find('{')
        end_idx = response_text.rfind('}') + 1
        json_str = response_text[start_idx:end_idx]
        
        return json.loads(json_str)
    
    except Exception as e:
        return {"error": str(e)}

if __name__ == "__main__":
    main()
