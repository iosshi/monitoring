from src.extraction.llm_client import GroqClient


def main():
    client = GroqClient()

    response = client.client.chat.completions.create(
        model=client.model,
        messages=[{"role": "user", "content": "Reply with OK"}],
        max_tokens=10,
    )
    print(response.choices[0].message.content)


if __name__ == "__main__":
    main()
